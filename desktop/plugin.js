import { createElement, useLayoutEffect, useRef } from 'react'
import {
  atom, Button, COMPOSER_AREAS, formatModifierToken, gatewayActivationEpoch, host,
  isEditableTarget, KEYBINDS_AREA, OVERLAY_SURFACE_SELECTOR,
  queryClient, useGatewayActivationEpoch, useQuery, useTheme, useValue
} from '@hermes/plugin-sdk'

const labels = { ordinary: 'Off', waiting: 'Pending', matched: 'Matched', skipped: 'Skipped', stopped: 'Stopped' }

// The focused owner scopes the chat. A multiplexed socket may have a different home.
function focusedProfile() {
  const s = host.state
  const owner = s.focusedSessionOwner.get()
  if (s.gateway.get() !== 'open' || s.connectionId.get() !== 'local' || host.activeConnectionId() !== 'local' ||
      owner?.connectionId !== 'local') return null
  const profile = owner.profile
  return typeof profile === 'string' && profile && profile.trim() === profile ? profile : null
}

function focusedRuntime() {
  if (!focusedProfile()) return null
  const s = host.state
  const id = s.focusedSessionId.get()
  if (id === null && s.activeSessionId.get() === null && s.focusedStoredSessionId.get() === null) return 'new'
  return typeof id === 'string' && id.trim() && id === id.trim() && id !== 'new' ? id : null
}

// Match the backend's decision order; never display arbitrary RPC text.
function refusalMessage(status, body) {
  if (typeof body.busy !== 'boolean') return
  const replaced = body.instance !== status.instance
  if (replaced || body.revision !== status.revision) {
    if ((replaced || body.revision > status.revision) && body.error === 'Chat state changed. Try again.') {
      return 'Lean: chat state changed. Try again.'
    }
    return
  }
  if (body.selected !== status.selected) return
  if (body.busy) {
    if (body.error === 'Chat busy. Try again shortly.') return 'Lean: chat busy. Try again shortly.'
  } else if (body.locked) {
    if (body.error === 'This chat has started or is busy. Start a new chat to change modes.') {
      return 'Lean: mode locked. Start a new chat to switch.'
    }
  } else if (!body.selected && body.error === 'Lean is off. Skills are disabled.') {
    return 'Lean is off. Skills are disabled.'
  }
}

async function request(id, profile, command, onRefusal) {
  if (!profile || profile !== focusedProfile() || id !== focusedRuntime()) throw new Error('Chat changed')
  const result = await host.request('slash.exec', { session_id: id, profile, command }, 8000)
  if (result?.type !== 'exec' || typeof result.output !== 'string') throw new Error('Lean status unavailable')
  const body = JSON.parse(result.output)
  if (body?.v !== 1 || typeof body.selected !== 'boolean' || typeof body.locked !== 'boolean' ||
      (body.busy !== undefined && (typeof body.busy !== 'boolean' || (body.busy && body.locked))) ||
      typeof body.state !== 'string' || !Object.hasOwn(labels, body.state) || typeof body.reason !== 'string' ||
      body.selected !== (body.state !== 'ordinary') || (!body.locked && body.selected && body.state !== 'waiting') ||
      typeof body.instance !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(body.instance) ||
      !Number.isSafeInteger(body.revision) || body.revision < 0) {
    throw new Error('Lean status unconfirmed')
  }
  if (body.error !== undefined) {
    onRefusal?.(body)
    throw new Error('Lean status unconfirmed')
  }
  return body
}

export default {
  id: 'lean', name: 'Lean', defaultEnabled: false,
  description: 'Toggle Lean before the first message in a local chat.',
  register(ctx) {
    // Neither actions slot passes a tile id. Never mirror a focused toggle into a second composer.
    const s = host.state
    const generation = atom(0)
    const registration = Date.now()
    const actions = new Map()
    // The native selection-to-composer chord ignores Alt. Keep Shift on both
    // platforms, and use physical Control on Mac (Cmd+Shift+L opens Browser).
    const mac = formatModifierToken('mod') === '⌘'
    const shortcut = mac ? 'ctrl+shift+l' : 'mod+alt+shift+l'
    const shortcutHint = mac ? '⌃⇧L' : 'Ctrl+Alt+Shift+L'
    // A preview can hide the focused primary and leave a different tile as
    // the only visible button. Check the host's routing marker, not position.
    const targetOf = el => {
      const data = el?.closest('[data-composer-target],[data-floating-composer-target]')?.dataset
      return data?.floatingComposerTarget ?? data?.composerTarget
    }
    const ownsFocus = (el, id) => {
      if (!el || !id) return false
      const target = targetOf(el)
      if (id === 'new' || id === s.activeSessionId.get()) return target === 'main'
      const stored = s.focusedStoredSessionId.get()
      return !!stored && target === `tile:${stored}`
    }
    const shown = el => el?.checkVisibility({visibilityProperty:true})
    const visible = () => [...actions.keys()].filter(shown)
    const writing = atom(null)
    let disposed = false, draftTimer = null, draftFailed = false, feedback = null
    const invalidate = () => generation.set(generation.get() + 1)
    function finishDraft(failed) {
      if (draftTimer !== null) clearTimeout(draftTimer)
      draftTimer = null
      draftFailed = failed
      if (!disposed) invalidate()
    }
    for (const source of [s.activeSessionId, s.focusedSessionId, s.focusedStoredSessionId, s.connectionId, s.gatewayProfile, s.gateway]) {
      ctx.onDispose(source.listen(invalidate))
    }
    const key = (version, epoch, profile, id) => ['lean', registration, version, epoch, profile, id]
    function refresh() {
      const profile = focusedProfile()
      const id = focusedRuntime()
      if (disposed || !id || id === 'new') return
      // A notification has no revision: even one hint could be another client's edit.
      // Visibility can change without a resize. Gate reads, not invalidations.
      const active = writing.get()
      if (active?.id === id && active.profile === profile) { active.recheck = true; return }
      const [button, other] = visible()
      if (other || !ownsFocus(button, id)) { invalidate(); return }
      const filter = { queryKey: key(generation.get(), gatewayActivationEpoch(), profile, id), exact: true, type: 'active' }
      // Cancel even the first, still empty read: a /lean may have overtaken
      // it. Keep confirmed data during same-scope reads, never across keys.
      void queryClient.cancelQueries(filter)
      return queryClient.refetchQueries(filter)
    }
    ctx.onDispose(host.onEvent('plugin.lean.changed', event => {
      if (event.session_id !== focusedRuntime() || (event.connectionId && event.connectionId !== 'local') ||
          (event.profile && event.profile !== focusedProfile())) return
      return refresh() // never trust an event (including replay) as a choice
    }))
    ctx.onDispose(s.busy.listen(refresh))
    ctx.onDispose(s.focusedSessionId.listen(() => finishDraft(false)))
    ctx.onDispose(s.focusedSessionOwner.listen((next, prev) => {
      if (next?.profile !== prev?.profile || next?.connectionId !== prev?.connectionId) {
        feedback = null
        finishDraft(false)
      }
    }))
    ctx.onDispose(() => { disposed = true; finishDraft(false) })

    function runShortcut() {
      if (disposed) return
      const [button, other] = visible()
      if (!button || button.disabled || other) return
      const doc = button.ownerDocument
      // Desktop invokes run synchronously without the KeyboardEvent. Only
      // inspect Chromium's current dispatch; never intercept the keyboard.
      const event = doc.defaultView?.event
      if (event?.repeat || event?.isComposing) return
      const focus = doc.activeElement
      if (focus?.closest('[data-terminal]') || (isEditableTarget(focus) &&
          !focus.closest('[data-slot="composer-root"]')?.contains(button))) return
      if ([...doc.querySelectorAll(OVERLAY_SURFACE_SELECTOR)].some(el =>
        shown(el) && el.firstElementChild?.getAttribute('data-slot') !== 'tooltip-content')) return
      return actions.get(button)?.()
    }

    function LeanAction() {
      const button = useRef(null)
      const { themeName, renderedMode } = useTheme()
      const hostBusy = useValue(s.busy)
      useLayoutEffect(() => {
        if (actions.has(button.current) && visible()[0] === button.current) refresh()
      }, [themeName, renderedMode])
      // Publish the same handler as onClick, only after React commits it.
      useLayoutEffect(() => { if (button.current) actions.set(button.current, toggle) })
      useLayoutEffect(() => {
        const el = button.current
        if (!el) return
        let mounted = true, wasShown = shown(el), target = targetOf(el)
        const syncVisibility = () => {
          if (disposed || !mounted) return
          const now = shown(el), next = targetOf(el)
          if (now === wasShown && target === next) return
          wasShown = now
          target = next
          invalidate()
        }
        const resize = typeof ResizeObserver === 'function' ? new ResizeObserver(syncVisibility) : null
        resize?.observe(el)
        // A tab can change visibility without resizing. Watch only this
        // button's ancestry, never mutations inside the chat or editor.
        const attrs = typeof MutationObserver === 'function' ? new MutationObserver(records => {
          if (records.some(r => r.attributeName === 'data-floating-composer-target')) watchParents()
          syncVisibility()
        }) : null
        function watchParents() {
          if (!attrs || disposed || !mounted) return
          attrs.disconnect()
          const attributeFilter = ['hidden','style','class','data-composer-target','data-floating-composer-target']
          for (let node = el; node; node = node.parentElement) attrs.observe(node, {attributes:true, attributeFilter})
        }
        // The parent layout effect attaches the portal after the child mounts.
        if (attrs && !el.isConnected) queueMicrotask(() => { watchParents(); syncVisibility() })
        else watchParents()
        invalidate()
        return () => {
          mounted = false
          resize?.disconnect(); attrs?.disconnect(); actions.delete(el); invalidate()
        }
      }, [])
      const version = useValue(generation)
      const active = useValue(writing)
      const epoch = useGatewayActivationEpoch()
      const profile = focusedProfile()
      const id = focusedRuntime()
      const sole = () => {
        const [first, other] = visible()
        return !other && first === button.current && ownsFocus(first, id)
      }
      const current = () => !disposed && sole() && id !== null && version === generation.get() &&
        epoch === gatewayActivationEpoch() && profile === focusedProfile() && id === focusedRuntime()
      // A disabled observer can still replace the queryFn of a shared key.
      // Park hidden and split buttons away from the visible session's query.
      const queryKey = key(version, epoch, profile, sole() ? id : null)
      const query = useQuery({
        queryKey, enabled: current() && id !== 'new', retry: false, gcTime: 0, staleTime: 0,
        refetchOnWindowFocus: true,
        refetchInterval: ({state: {data, status}}) => {
          if (status === 'error') return 30000
          if (data?.busy) return 1500
          if (!data?.locked) return 6000
          return ['ordinary','stopped'].includes(data.state) ? false : 30000
        },
        refetchIntervalInBackground: false, networkMode: 'always',
        queryFn: async () => {
          if (!current()) throw new Error('Chat changed')
          const write = writing.get()
          if (write?.id === id && write.profile === profile) write.recheck = true // a focus refresh or poll raced the write
          return request(id, profile, 'lean ui')
        }
      })
      const draft = id === 'new' && current() && draftTimer === null
      const status = draft ? {state:'ordinary', locked:false, selected:false, reason:'New chat.'}
        : id !== 'new' && (active?.id !== id || active.profile !== profile) && current() && !query.isError ? query.data : null
      const disabled = !!active || !status || status.locked || status.busy || query.isFetching || hostBusy
      async function toggle() {
        if (disabled || writing.get() || !current() || s.busy.get()) return
        if (draft) {
          // No session exists yet. The native 'new' target checks both primary
          // IDs synchronously and owns creating the session, draft and files.
          // Never replay the choice against a later runtime.
          draftFailed = false
          const unconfirmed = () => { if (draftTimer === timer) finishDraft(true) }
          const timer = setTimeout(unconfirmed, 12000)
          draftTimer = timer
          feedback = { id, profile, epoch, version: version + 1 }
          invalidate()
          try {
            if (!host.composer.submit('new', '/lean')) unconfirmed()
          } catch { unconfirmed() }
          return
        }
        const live = queryClient.getQueryState(queryKey)
        if (live?.status !== 'success' || live.fetchStatus !== 'idle' || live.data !== status) return
        const write = { id, profile, epoch, version, recheck: false }
        writing.set(write)
        let receipt
        try {
          const command = `lean ui ${status.selected ? 'off' : 'on'} ${status.instance} ${status.revision}`
          receipt = await request(id, profile, command, body => {
            const message = refusalMessage(status, body)
            if (message && current()) host.notify?.({kind:'warning', message, durationMs:5000})
          })
        } catch {
          // Never retry a write, including a lost acknowledgement or a stale revision.
        } finally {
          if (!disposed && profile === focusedProfile() && id === focusedRuntime()) {
            const exact = current() && receipt?.instance === status.instance &&
              receipt.revision === status.revision + 1 && receipt.busy === false && !receipt.locked &&
              receipt.state === (status.selected ? 'ordinary' : 'waiting')
            // Update only the still-observed query. Never seed a future key:
            // events between seeding and mount could miss its inactive observer.
            if (exact && !write.recheck && !s.busy.get() && queryClient.getQueryState(queryKey) === live) {
              queryClient.setQueryData(queryKey, receipt)
            } else {
              if (exact) feedback = { id, profile, epoch, version: version + 1 }
              invalidate()
            }
          }
          writing.set(null)
        }
      }
      const lock = status?.locked
      const stopped = status?.state === 'stopped'
      const enabled = status?.state === 'waiting' || status?.state === 'matched'
      const hint = active ?? feedback
      const pending = !status && !query.isError && hint?.version === version &&
        hint.id === id && hint.profile === profile && hint.epoch === epoch && current()
      const busy = !lock && (status?.busy || hostBusy)
      // A stopped or ineligible chat can also be locked without a first admission.
      const mode = lock ? 'Mode locked. Start a new chat or branch to switch.'
        : busy ? 'Busy. Try again shortly.' : query.isFetching ? 'Refreshing.'
        : `${status?.selected ? 'Deactivate Lean' : 'Activate Lean'} before the first message is accepted.`
      const detail = draft && draftFailed ? 'Lean: selection unconfirmed. Click to retry or send /lean on its own.'
        : status ? `Lean · ${labels[status.state]}: ${status.reason} ${mode}`
        : visible().length > 1 ? 'Lean: in split view, send /lean in the target chat.'
        : id && button.current && !ownsFocus(button.current, id) ? 'Lean: could not verify the target chat. Send /lean there.'
        : s.gateway.get() !== 'open' ? 'Lean: disconnected. Status unconfirmed.'
        : pending ? 'Lean: selection unconfirmed. Waiting for a reply.'
        : query.isError ? 'Lean: could not read status. Check with /lean status.'
        : 'Lean: local chat status unconfirmed.'
      const title = disabled ? detail : `${detail} Default shortcut: ${shortcutHint}. Change it in Settings.`
      return createElement(Button, {
        ref: button,
        type: 'button', variant: status?.selected ? 'chip' : 'ghost', size: 'xs', title, disabled, onClick: toggle,
        'data-lean-state': status?.state ?? 'unknown', 'data-lean-locked': String(lock ?? 'unknown'),
        'aria-pressed': status?.selected, 'aria-label': title, 'aria-live': 'polite', 'aria-busy': pending,
        style: { minHeight: 24, minWidth: '6em', paddingInline: 6, borderRadius: 6, pointerEvents: 'auto',
          opacity: status ? 1 : pending ? 0.9 : 0.65, cursor: disabled ? 'default' : 'pointer',
          color: status?.selected ? 'var(--ui-text-primary)' : 'var(--ui-text-secondary)',
          border: enabled ? '1px solid color-mix(in srgb, var(--ui-blue) 72%, var(--ui-text-primary))' : '1px solid transparent',
          // The SDK hover rules still apply when pointer events are restored for title.
          boxShadow: disabled ? 'none' : undefined,
          backgroundColor: stopped ? 'color-mix(in srgb, var(--dt-destructive) 24%, transparent)'
            : status?.state === 'skipped' ? 'color-mix(in srgb, var(--ui-yellow) 28%, transparent)'
            : enabled ? 'color-mix(in srgb, var(--ui-blue) 12%, transparent)'
            : pending ? 'color-mix(in srgb, var(--ui-blue) 18%, transparent)'
            : disabled ? 'transparent' : undefined }
      }, 'Lean')
    }
    ctx.register({ id: 'toggle', area: KEYBINDS_AREA, data: {
      id: 'lean.toggle', category: 'composer', label: 'Toggle Lean', defaults: [shortcut], run: runShortcut
    } })
    ctx.register({ id: 'mode', area: COMPOSER_AREAS.actions, order: 1000, render: () => createElement(LeanAction) })
  }
}