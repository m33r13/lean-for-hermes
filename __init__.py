"""Session-scoped skill selection for the in-process GUI gateway."""
from contextlib import nullcontext, suppress
from dataclasses import dataclass
import json

from .authority import BranchStart, Gateway, notify
from .selection import digest, locate, request_head, select

UNKNOWN = 'Could not verify this chat. Nothing changed.'
NEEDED = {'skill_view', 'skills_list'}
WAIT = 'Lean active. Awaiting verification.'
SELECTED = 'Lean activated.'
ORDINARY = 'Lean is off.'
NO_RECORD = 'Lean is off. Any previous selection was lost.'
LOCKED = 'This chat has started or is busy. Start a new chat to change modes.'
MATCHED = 'Lean matched the last main request at execution. Delivery not verified.'
SKIPPED = 'Skipped batched input. Lean will resume on the next single message.'


@dataclass
class Choice:
    tab: str
    key: str
    turn: object = ''  # empty, observed ID, or a non-matching marker after reload
    pending: tuple | None = None
    status: str = WAIT
    disabled: bool = False
    branch: BranchStart | None = None

    @property
    def state(self):
        if self.disabled:
            return 'stopped'
        return {MATCHED: 'matched', SKIPPED: 'skipped'}.get(self.status, 'waiting')

    def stop(self, why='could not verify which chat owns the main request'):
        self.disabled = True
        self.pending = None
        self.status = f'Lean stopped: {why}.'


ROUTE = ('model', 'provider', 'base_url', 'api_mode')


def receipt(event, request):
    slot = locate(request, event['api_mode'])
    if not slot:
        return None
    path, prefix, text = slot
    # A provider fallback may start a new build, never certify an older one.
    route = digest(json.dumps([event[k] for k in ROUTE]))
    return event['api_request_id'], route, path, prefix, digest(text)


def supported(event, agent, request):
    mode = event.get('api_mode')
    if mode not in ('codex_responses', 'chat_completions', 'anthropic_messages'):
        return 'unsupported request format'
    if (not isinstance(request, dict) or not isinstance(event.get('model'), str) or not event['model'].strip()
            or request.get('model') != event['model'] or any(k not in event or event[k] != getattr(agent, k, None)
                                                         for k in ROUTE)):
        return 'request route does not match the active agent'
    extra = request.get('extra_body')
    if extra is not None and (not isinstance(extra, dict) or
                              {'model', 'input', 'messages', 'instructions', 'system', 'tools'}.intersection(extra)):
        return 'conflicting request overrides'
    tools = request.get('tools')
    if not isinstance(tools, list):
        return 'missing tool definitions'
    listed = set()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if mode == 'anthropic_messages':
            if not isinstance(tool.get('input_schema'), dict):
                continue
        elif tool.get('type') != 'function':
            continue
        elif mode == 'chat_completions':
            tool = tool.get('function')
        if isinstance(tool, dict) and isinstance(tool.get('name'), str):
            listed.add(tool['name'])
    missing = NEEDED - listed.intersection(agent.valid_tool_names)
    if missing:
        return 'missing tools: ' + ', '.join(sorted(missing))
    return None


class Lean:
    hooks = ()
    handle = None

    def __init__(self, ctx):
        from hermes_constants import get_hermes_home
        self.ctx = ctx
        self.gateway = Gateway(get_hermes_home())

    def registered(self):
        return (not self.gateway.retired and self.handle and self.handle.active
                and self.hooks and all(h and h.active for h in self.hooks)
                and self.ctx._manager._plugin_commands.get('lean', {}).get('handler') == self.command)

    def ready(self):
        loaded = self.ctx._manager._plugins.get(self.ctx.plugin_id)
        return (self.registered() and loaded and loaded.enabled and not loaded.error
                and getattr(loaded.module, 'Lean', None) is type(self))

    def command(self, raw_args, *, session_id='', session_key='', platform='', source=None, **_):
        arg = raw_args.strip()
        parts = arg.split()
        ui = parts[:1] == ['ui']
        if ui and len(parts) == 4 and parts[1] in ('on', 'off'):
            action = '' if parts[1] == 'on' else 'off'
        elif arg in ('', 'status', 'off', 'ui'):
            action = arg
        else:
            return 'Usage: /lean | /lean status | /lean off'
        if platform != 'local' or not self.handle or not self.handle.active:
            return UNKNOWN
        if not self.ready() or self.gateway.restoring:
            return UNKNOWN  # a poll must not create an empty slot before handoff
        from agent.skill_utils import parse_config_string_list
        from hermes_cli.config import load_config_readonly

        changed = False

        def decide(action, slot, tab, sid, fresh, current):
            nonlocal changed
            if not self.ready():
                return UNKNOWN
            choice = slot.choice
            if action == 'status' and choice:
                return choice.status
            start = False if choice and (choice.turn or choice.disabled) else fresh()
            busy = start is None
            locked = not start and not busy
            ordinary = NO_RECORD if locked and not slot.revision else ORDINARY
            if action == 'status':
                return ordinary
            error = ''
            # Commands and button share one decision under the same live gate.
            # An old tile cannot change a new instance or undo a newer click.
            if action != 'ui':
                if ui and parts[2:] != [slot.instance, str(slot.revision)]:
                    error = 'Chat state changed. Try again.'
                elif busy:
                    error = 'Chat busy. Try again shortly.'
                elif locked:
                    error = LOCKED
                elif not choice and disabled and action != 'off':
                    error = 'Lean is off. Skills are disabled.'
                else:
                    # _fresh may have overlapped retirement. Serialize only
                    # the commit with the snapshot, never the SQL probe.
                    with self.gateway.guard:
                        if self.gateway.frozen or not self.ready() or not current():
                            return UNKNOWN
                        if action == 'off':
                            slot.set_choice(None)
                        elif not choice:
                            slot.set_choice(Choice(tab, sid, branch=start if isinstance(start, BranchStart) else None))
                        changed = slot.choice is not choice
            if not ui:
                return error or (SELECTED if slot.choice else 'Lean deactivated.')
            choice = slot.choice
            # Under the slot guard: only a UI read that saw a pending build
            # needs another completion hint for the same turn and revision.
            if action == 'ui' and choice and choice.pending is not None:
                slot.announced = None
            data = dict(v=1, instance=slot.instance, revision=slot.revision, locked=locked, busy=busy,
                        selected=bool(choice), state=choice.state if choice else 'ordinary',
                        reason=choice.status if choice else ordinary)
            if error:
                data['error'] = error
            return json.dumps(data, ensure_ascii=False, separators=(',', ':'))

        try:
            cfg = (load_config_readonly().get('agent') or {}) if not action else {}
            disabled = 'skills' in parse_config_string_list(cfg.get('disabled_toolsets'))
            result = self.gateway.command(action, session_id, session_key, source, decide)
            if changed:
                notify(self.ctx, session_id)
            return result or UNKNOWN
        except Exception:
            return UNKNOWN

    def match(self, event):
        if self.ready():
            live = self.gateway.viewer()
            if live is not None:
                return self.gateway.match(self.ctx, live, event)
        return nullcontext(None)

    def observe(self, **event):
        with self.match(event) as found:
            if not found:
                return
            choice, _, kind = found
            if choice.pending or (not choice.turn and not choice.branch and event.get('is_first_turn') is not True):
                choice.stop('previous request unverified or starting point unknown')
                return
            # Only verified admissions can establish the start. A hidden first
            # turn consumes the lock but never gets an edit or a success receipt.
            choice.turn = event['turn_id']
            if kind != 'hidden':
                choice.status = SKIPPED if kind == 'batch' else WAIT

    def request(self, *, request, **event):
        with self.match(event) as found:
            if not found or found[2] != 'single':
                return
            choice, agent, _ = found
            rid = event.get('api_request_id')
            if rid and rid != agent._current_api_request_id:
                return
            # Retries reuse the ID. A new build cannot certify an unwitnessed earlier attempt.
            if not rid or choice.turn != event['turn_id'] or choice.pending:
                return choice.stop('missing request ID or previous request unverified')
            if reason := supported(event, agent, request):
                return choice.stop(reason)
            changed = select(request, agent._cached_system_prompt, event['api_mode'])
            if not changed:
                return choice.stop('unrecognized Skills format')
            choice.status = WAIT
            choice.pending = receipt(event, changed)
            return {'source': 'lean', 'request': changed}

    def execute(self, *, request, next_call, middleware_trace=(), **event):
        # match stops an identified choice on verification errors. Never wrap the downstream call.
        with suppress(Exception), self.match(event) as found:
            if found and found[2] == 'single':
                choice, agent, _ = found
                rid = event.get('api_request_id')
                if not rid or rid == agent._current_api_request_id:
                    reason = supported(event, agent, request)
                    if (reason or not rid or not choice.pending or choice.turn != event['turn_id']
                            or choice.pending != receipt(event, request)
                            or not isinstance(middleware_trace, (list, tuple))
                            or sum(isinstance(item, dict) and item.get('source') == 'lean' for item in middleware_trace) != 1):
                        choice.stop(reason or 'the request changed before execution')
                    else:
                        choice.pending = None
                        choice.status = MATCHED
        return next_call()  # outside the guard; no iteration, retries or exception handling


def _sweep(manager, *, retiring=False):
    # Expect unload and both notifications synchronously from the same
    # discovery invocation. Overlapping invocations have distinct live frames.
    # Keep only the identity, never the frame, its locals or the load worker.
    import sys
    frame = sys._getframe(1)
    discovery = type(manager).discover_and_load.__code__
    while frame:
        if frame.f_code is discovery:
            return None if retiring else id(frame)
        if retiring and frame.f_code is type(manager).unload.__code__:
            caller = frame.f_back
            return id(caller) if caller and caller.f_code is discovery else None
        frame = frame.f_back
    return None


def _handoff(plugin):
    # Unload-all parks process-only leases; targeted
    # unload disposes them. Parking alone is NOT proof of a successful sweep.
    ctx = plugin.ctx
    manager, key = ctx._manager, ctx.plugin_id
    kind = 'lean.live.v1'
    parked = [h for h in manager._persistent_carryover
              if h.active and (h.plugin_key, h.kind, h.key) == (key, kind, key)]
    gateway = plugin.gateway
    origin = getattr(parked[0], 'lean_sweep', None) if len(parked) == 1 else None
    # Discovery installs a fresh signature tuple before unload, even for an
    # unchanged tree. A failed scan can leave leases parked for another sweep.
    # Reject those on the registration worker; only the origin can confirm.
    gateway.restoring = (origin is not None and getattr(parked[0], 'lean_scan', None)
                         is manager.tree_signature)
    if not gateway.restoring:
        parked.clear()
    lease = ctx._track(kind, key, gateway.retire, persistent=True)
    lease.lean_gateway = gateway

    listeners = []

    def clear():
        with gateway.guard:
            remove = listeners[:]
            listeners.clear()
            parked.clear()
            gateway.restoring = False
        for unsubscribe in remove:
            unsubscribe()

    def retire():
        with gateway.guard:
            source = parked[0].lean_gateway if len(parked) == 1 and parked[0].active else None
        lease.lean_sweep = _sweep(manager, retiring=True)
        lease.lean_scan = manager.tree_signature
        if not plugin.ready() or lease.lean_sweep is None:
            lease.dispose()  # failed registration or incomplete old handles
        gateway.retire()
        if source and lease.active:
            gateway.forward(source)
        clear()

    def confirmed(keys):
        # Even the listener snapshot can belong to an older discovery. It
        # must neither consume our source nor run our cleanup, ready or not.
        if _sweep(manager) != origin:
            return
        try:
            with gateway.guard:
                source = parked[0].lean_gateway if len(parked) == 1 and parked[0].active else None
            if key in keys and source and plugin.ready():
                gateway.inherit(source, Choice)
        finally:
            clear()

    try:
        if gateway.restoring:
            listeners.append(manager.on_plugins_reloaded(confirmed))
            # Explicit unload-all followed by discovery is a new load.
            listeners.append(manager.on_plugin_loaded(lambda items: clear() if _sweep(manager) == origin and any(
                item['key'] == key for item in items) else None))
        handle = ctx.on_unload(retire)
        if not handle or not handle.active or not plugin.registered():
            raise RuntimeError('Lean registration expired')
    except Exception:
        clear()
        lease.dispose()
        raise


def register(ctx):
    plugin = Lean(ctx)
    plugin.handle = ctx.register_command('lean', plugin.command, description='Activate Lean for this new chat',
                                         args_hint='[off|status]', busy_policy='dispatch')
    if plugin.handle is not None:
        # Publish only a complete set; the host owns rollback on load failure.
        plugin.hooks = (ctx.register_hook('pre_llm_call', plugin.observe),
                        ctx.register_middleware('llm_execution', plugin.execute),
                        ctx.register_middleware('llm_request', plugin.request))
        if plugin.registered():
            _handoff(plugin)