"""In-process GUI sessions on the Hermes gateway."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from secrets import token_hex
from threading import RLock
from weakref import WeakKeyDictionary, ref


def observed_agent(ctx, event):
    """Require the host's actual loop observation, not just inherited task vars."""
    from agent.turn_observer_lifecycle import _current
    view = _current.get()
    sid = event.get('session_id')
    if (not view or not view.pending or not sid or not event.get('task_id')
            or not event.get('turn_id') or event.get('platform') != 'desktop'
            or event.get('parent_session_id') or ctx.in_delegated_child(include_subprocesses=True)
            or ctx.fork_origin() or ctx.turn_origin() is not None
            or any(view.pending.get(k) != event.get(k) for k in ('session_id', 'task_id', 'turn_id', 'platform'))):
        return None
    agent = view.agent
    if (agent.session_id != sid or agent._current_turn_id != event['turn_id']
            or agent._current_task_id != event['task_id']):
        return None
    return agent


def notify(ctx, sid):
    # A hint only: no choice, text or ticket on the replayable event stream.
    # Never let delivery failure change the command or model request.
    try:
        ctx.emit_to_session(sid, 'changed', {})
    except Exception:
        pass


@dataclass
class _Slot:
    identity: tuple
    owner: ref
    live: ref
    guard: object = field(default_factory=RLock)
    choice: object = None
    instance: str = field(default_factory=lambda: token_hex(12))
    revision: int = 0
    watermark: int | None = None
    checking: bool = False
    announced: tuple | None = None

    @contextmanager
    def observing(self, ctx):
        changed = False
        try:
            with self.guard:
                try:
                    yield
                finally:
                    choice = self.choice
                    if choice and choice.state != 'waiting':
                        # Multiple tool calls re-enter waiting/matched in one turn.
                        marker = (self.revision, choice.turn, choice.state)
                        if marker != self.announced:
                            self.announced = marker
                            changed = True
        finally:
            if changed:
                notify(ctx, self.identity[2])

    def idle_mark(self, gate):
        # Check both admission conditions together. One snapshot,
        # no payload. Policy changes can advance generation and wake a drain
        # without admitting a turn. An unsettled row is never proof of idle.
        try:
            owner, live = self.owner(), self.live()
            sid = self.identity[2]
            if (not owner or not live or live.claim_gate is not gate or not self.belongs(owner, live)
                    or sid in owner.executing or sid in owner.adopted):
                return None
            rows = owner.persistence.admissions._store.holder()._read_all("""
                SELECT COALESCE(MAX(seq), 0) FROM session_admissions
                WHERE target_session_id = ? AND status = 'terminal'
                HAVING NOT EXISTS (SELECT 1 FROM session_admissions
                    WHERE target_session_id = ? AND status IN ('queued','started','unknown'))
                """, (sid, sid))
            if rows and type(rows[0][0]) is int and sid not in owner.executing:
                return rows[0][0]
        except Exception:
            pass
        return None

    def belongs(self, owner, live):
        epoch, instance, sid, route = self.identity
        return (self.owner() is owner and self.live() is live
                and (epoch, instance, route) == (owner.epoch, owner.instance_id, live.route)
                and owner.sessions.get(sid) is live)

    def set_choice(self, value):
        if value is not self.choice:
            self.choice = value
            self.revision += 1


@dataclass(frozen=True)
class BranchStart:
    generation: int


def _branch_start(owner, live, sid):
    # Branch has a new binding but a transcript copied through a host watermark.
    # Neither a title, a parent alone, nor a client-supplied request ID suffices.
    store = owner.persistence
    receipt = store.bindings.receipt(sid)
    if not (re.fullmatch(r'branch:[0-9a-f]{32}', receipt.request_id)
            and receipt.legacy_session_id is None and receipt.lineage == (sid,)
            and receipt.route == live.route and receipt.profile_id == owner.profile_id
            and receipt.principal_id == live.source.user_id
            and receipt.session_id == receipt.current_target == store.bindings.validate_lineage(receipt) == sid):
        return False
    branch = store.sessions.get(sid)
    if (branch.lineage_kind.value == 'branch' and not branch.reset_from
            and branch.parent_session_id and branch.parent_session_id == branch.branched_from != sid
            and branch.session_key == live.route and branch.chat_id == sid
            and type(branch.fork_after_row_id) is int and branch.fork_after_row_id >= 0
            and (store.messages.active_watermark(sid).last_active or 0) == branch.fork_after_row_id
            and type(branch.runtime_generation) is int and branch.runtime_generation >= 0):
        return BranchStart(branch.runtime_generation)
    return False


def _fresh(owner, live, sid):
    # An idle session with no messages can already have a queued submission.
    store = owner.persistence
    row = store.sessions.list_row(sid)
    if not (row is not None and row.session_id == sid
            and row.ended_at is None and not row.hidden and not row.archived
            and owner.sessions.get(sid) is live and not owner.retiring
            and sid not in owner.executing and sid not in owner.adopted):
        return False
    if live.claim_gate.locked() or live.mutation_lock.locked():
        # None is transient, not permission to write or a permanent lock.
        return False if store.admissions.has_pending(session_ids=(sid,)) else None
    if store.lineage.is_fork_child(sid):
        start = _branch_start(owner, live, sid)
    else:
        start = row.message_count == 0 and store.lineage.conversation_root(sid) == sid
    # Last read under the slot lock: without a status filter this SELECT 1
    # includes cancelled and terminal admissions. Never fetch their payload.
    return (start and store.lineage.lineage(sid) == (sid,) and store.bindings.lineage_owner(sid) == sid
            and not store.admissions.has_pending(session_ids=(sid,)) and start)


def _first_branch_execution(store, sid, base, generation):
    if type(generation) is not int or generation <= base:
        return False
    if generation == base + 1:
        return True
    # A policy change can also increment the generation. Every
    # intervening step needs its own committed receipt; never count a deferred
    # request or a generation occupied by a missed turn. Read one number only.
    rows = store.admissions._store.holder()._read_all("""
        SELECT COUNT(DISTINCT json_extract(value, '$.result.execution_generation'))
        FROM state_meta WHERE key GLOB 'gateway.mutation.v1.*' AND json_valid(value)
          AND json_extract(value, '$.result.session_id') = ?
          AND json_extract(value, '$.result.operation') IN ('reasoning', 'model', 'workspace')
          AND COALESCE(json_extract(value, '$.result.status'), '') != 'deferred'
          AND json_type(value, '$.result.execution_generation') = 'integer'
          AND json_extract(value, '$.result.execution_generation') > ?
          AND json_extract(value, '$.result.execution_generation') < ?
        """, (sid, base, generation))
    return rows[0][0] == generation - base - 1


def _submission_shape(data):
    first = data.get('submission_id')
    if not isinstance(first, str) or not first.strip():
        return False
    if set(data) == {'submission_id'}:
        return True
    ids = data.get('submission_ids')
    return (set(data) == {'submission_id', 'submission_ids'} and isinstance(ids, list)
            and bool(ids) and ids[0] == first and all(isinstance(i, str) and i.strip() for i in ids)
            and len(ids) == len(set(ids)))


class Gateway:
    def __init__(self, home):
        self.home = home
        self.guard = RLock()
        self.slots = WeakKeyDictionary()
        self.retired = False
        self.frozen = False
        self.restoring = False

    def retire(self):
        with self.guard:
            if self.frozen:
                return
            self.frozen = True
            entries = list(self.slots.items())
        # Freeze writes, not requests. Unfinished checks keep the original
        # watermark instead of rebasing after an unobserved gap.
        for gate, slot in entries:
            choice = slot.choice
            if choice and not choice.disabled and not slot.checking:
                slot.watermark = slot.idle_mark(gate)
        with self.guard:
            self.retired = True

    def forward(self, previous):
        # Flatten unclaimed slots; never retain a chain of gateways.
        owner = self._owner()
        if not owner or not previous.retired or previous.home != self.home:
            return
        with previous.guard:
            entries = list(previous.slots.items())
        with self.guard:
            for gate, old in entries:
                live = old.live()
                if (gate not in self.slots and live and live.claim_gate is gate
                        and old.belongs(owner, live) and old.choice):
                    self.slots[gate] = old

    def inherit(self, previous, choice_type):
        # A sweep replaces even the package's submodules. Rebuild local types,
        # never share a mutable choice, an execution receipt or a UI token.
        owner = self._owner()
        if not owner or not previous.retired or previous.home != self.home:
            return
        with previous.guard:
            entries = list(previous.slots.items())
        for gate, old in entries:
            live = old.live()
            if not old.choice or live is None or live.claim_gate is not gate or not old.belongs(owner, live):
                continue
            with old.guard:
                prior = old.choice
                if not prior or (prior.key, prior.tab) != old.identity[2:]:
                    continue
                slot = _Slot(old.identity, old.owner, old.live)
                branch = BranchStart(prior.branch.generation) if prior.branch else None
                choice = choice_type(prior.tab, prior.key, branch=branch)
                # Remember only that a first turn occurred. A new observation
                # must supply the turn ID before any new request can match.
                if prior.turn:
                    choice.turn = object()
                if prior.disabled:
                    choice.disabled, choice.status = True, prior.status
                elif prior.pending is not None:
                    choice.stop('selection was lost during reload because a request was unverified')
                elif prior.state in ('matched', 'skipped'):
                    # Carry the result through nested sweeps. Commands stay fenced
                    # until the final idle check, which can still stop this choice.
                    choice.status = prior.status
                slot.set_choice(choice)
            with self.guard:
                # Publish the fence BEFORE reading the final watermark. A
                # racing callback stops the choice instead of waiting for SQL.
                if (self.frozen or gate in self.slots or live.claim_gate is not gate
                        or not slot.belongs(owner, live)):
                    continue
                slot.checking = not choice.disabled
                slot.watermark = getattr(old, 'watermark', None)
                self.slots[gate] = slot
            if slot.checking:
                mark = slot.idle_mark(gate)
                with slot.guard:
                    if mark is None or mark != getattr(old, 'watermark', None):
                        choice.stop('selection was lost because the chat could not be confirmed idle throughout reload')
                    slot.checking = False

    def _owner(self):
        from gateway.session_cron import owner_for_home
        from hermes_constants import get_hermes_home

        if get_hermes_home() != self.home:
            return None
        bound = owner_for_home(self.home)
        if not bound:
            return None
        owner, _ = bound
        if not owner.retiring and owner.persistence.scope.profile_dir.resolve() == self.home:
            return owner
        return None

    def command(self, arg, sid, route, source, decide):
        from gateway.session_context import bound_session_env
        from gateway.session_managed_worker import policy_if_managed
        from gateway.session_policy import policy_for_source

        if (not sid or not route or not source or sid == route
                or bound_session_env('HERMES_SESSION_ID') != sid
                or bound_session_env('HERMES_SESSION_KEY') != route
                or bound_session_env('HERMES_SESSION_CHAT_ID') != sid):
            return None
        owner = self._owner()
        live = owner.sessions.get(sid) if owner else None
        if not live or live.route != route or live.source is not source:
            return None
        policy = policy_for_source(owner.runner, source)
        if (not policy or policy.source != 'gui' or policy.platform != 'desktop'
                or policy_if_managed(policy) is not None):
            return None
        identity = (owner.epoch, owner.instance_id, sid, route)
        # The gate is unique to this live instance. Do not acquire asyncio locks
        # from the command thread, or retain the owner/session in plugin state.
        gate = live.claim_gate
        with self.guard:
            if self.frozen or self.restoring:
                return None
            slot = self.slots.get(gate)
            if slot is None:
                slot = self.slots[gate] = _Slot(identity, ref(owner), ref(live))

        def current():
            # The home lookup checks the owner registry, not its event loop or database.
            return (self._owner() is owner and live.claim_gate is gate and live.source is source
                    and slot.belongs(owner, live))

        with slot.guard:
            if self.frozen or identity != slot.identity or not slot.belongs(owner, live):
                return None
            # Preserve M2's per-chat first-submit ordering. The retirement
            # guard is not held here and never waits on the slot or store.
            result = decide(arg, slot, route, sid, lambda: _fresh(owner, live, sid), current)
            # A read can race replacement during the same freshness query as a write.
            if arg in ('ui', 'status') and (self.frozen or not current()):
                return None
            return result

    def viewer(self):
        with self.guard:
            if not self.slots:
                return None
        from gateway.session_ingress import viewer_turn
        return viewer_turn.get()

    def _verified(self, live, slot, msg):
        from gateway.session_context import bound_session_env

        owner = self._owner()
        sid, route = slot.choice.key, slot.choice.tab
        if owner is None:
            return False
        # A queued cancellation temporarily borrows the running event stream.
        # Snapshot only in-memory metadata; never do I/O under the stream lock.
        with live.event_stream.lock:
            stamp = dict(live.event_stream.execution)
            generation = owner.executing.get(sid)
        if (not slot.choice.turn and slot.choice.branch
                and not _first_branch_execution(owner.persistence, sid, slot.choice.branch.generation, generation)):
            return False
        return (slot.belongs(owner, live) and (sid, route) == slot.identity[2:]
                and bound_session_env('HERMES_SESSION_KEY') == route and msg.source is live.source
                and msg.message_id and stamp.get('admission_id') == msg.message_id
                and stamp.get('authority_epoch') == owner.epoch and stamp.get('execution_generation')
                and stamp['execution_generation'] == generation)

    @contextmanager
    def match(self, ctx, live, event):
        from gateway.session_context import _SESSION_TURN_EVENT
        from gateway.session_display import admission_display, admission_submission
        from gateway.session_finite import is_finite_turn, unattended_turn, hermes_launched_turn
        from gateway.session_ingress import executing_admission

        with self.guard:
            slot = self.slots.get(live.claim_gate)
        if slot is None or event.get('session_id') != slot.identity[2]:
            yield None
            return
        with slot.observing(ctx):
            choice = slot.choice
            if self.retired or not choice or choice.disabled:
                yield None
                return
            try:
                msg = _SESSION_TURN_EVENT.get()
                agent = observed_agent(ctx, event)
                if (not agent or not executing_admission.get() or is_finite_turn() or unattended_turn()
                        or hermes_launched_turn() or not msg or msg.internal):
                    yield None
                    return
                if slot.checking:
                    choice.stop('selection was lost because a request arrived during reload')
                    yield None
                    return
                submission = admission_submission(msg)
                display = admission_display(msg).get('kind')
                if (display not in (None, 'hidden') or not _submission_shape(submission)
                        or not self._verified(live, slot, msg)):
                    choice.stop()
                    yield None
                    return
                # The batch projection may omit automated members, even if only
                # one viewer ID remains. It is never a single editable request.
                kind = 'hidden' if display else 'batch' if 'submission_ids' in submission else 'single'
                yield choice, agent, kind
            except Exception:
                choice.stop()
                raise