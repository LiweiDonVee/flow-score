/** Scoped, default-deny tool admission. This is a tool boundary, not an OS sandbox. */
import * as NativeExecutor from '@deepseek-ai/dsh-tool-executor-native'
export const name = 'capability-workspace-guard'
export const inject = ['tools', 'agents']

const FORBIDDEN = new Set(['run_code', 'pwsh', 'bash', 'execute', 'shell', 'read',
  'write', 'edit', 'working_directory'])

export function guardConfig(config = {}) {
  const allowedTools = config.allowedTools ?? []
  const requiredTools = config.requiredTools ?? []
  const agentLocalTools = config.agentLocalTools ?? []
  for (const [field, values] of Object.entries({allowedTools, requiredTools, agentLocalTools})) {
    if (!Array.isArray(values) || values.some(value => typeof value !== 'string'
      || !value.trim() || value !== value.trim()) || new Set(values).size !== values.length) {
      throw Error(`workspace-guard ${field} must be an array of distinct nonempty tool names`)
    }
  }
  for (const tool of allowedTools) {
    if (FORBIDDEN.has(tool)) throw Error(`workspace-guard cannot admit general execution or filesystem tool ${tool}`)
  }
  if (requiredTools.some(tool => !allowedTools.includes(tool))) {
    throw Error('workspace-guard requiredTools must be a subset of allowedTools')
  }
  if (agentLocalTools.some(tool => !allowedTools.includes(tool))) {
    throw Error('workspace-guard agentLocalTools must be a subset of allowedTools')
  }
  return {allowedTools: [...allowedTools], requiredTools: [...requiredTools], agentLocalTools: [...agentLocalTools]}
}

/** Pure admission check, with definition identity fixed before the Agent is published. */
export function admissionReason(exec, allowed, records, getTool, active = true) {
  if (!active) return 'WORKSPACE_GUARD_CLOSED: this protected composition is no longer active'
  if (!exec.agent) return 'WORKSPACE_GUARD_AGENT_REQUIRED: a bound Agent must own this call'
  if (!allowed.has(exec.name)) return `WORKSPACE_TOOL_DENIED: ${exec.name} is not an admitted workspace capability`
  const pinned = records.get(exec.agent)
  if (!pinned) return 'WORKSPACE_GUARD_UNBOUND: the Agent has not completed protected capability admission'
  const expected = pinned.get(exec.name)
  if (!expected) return `WORKSPACE_TOOL_UNAVAILABLE: ${exec.name} was not admitted in this Agent composition`
  if (getTool(exec.name, exec.agent) !== expected) {
    return `WORKSPACE_TOOL_CHANGED: ${exec.name} no longer matches its admitted definition; reopen the protected Agent`
  }
  return undefined
}

/** Public SDK membership is supplied separately so the admission core stays testable. */
export function installGuard(ctx, config, belongsToComposition) {
  const {allowedTools, requiredTools, agentLocalTools} = guardConfig(config)
  const allowed = new Set(allowedTools)
  let records = new WeakMap()
  let pending = new WeakMap()
  let restrictions = new WeakMap()
  let active = true

  // These public calls require a scoped context and are owned by this plugin's fiber.
  ctx.plugin(NativeExecutor)
  ctx.tools.guard(exec => admissionReason(exec, allowed, records,
    (tool, agent) => ctx.tools.get(tool, agent), active))

  // rc.1 announces creation serially after composing every preset child plugin and
  // before publishing work. Capture each real Agent separately, including children.
  function bind(agent, allowPending = false) {
    if (records.has(agent)) return
    const pinned = new Map()
    for (const tool of allowedTools) {
      const definition = ctx.tools.get(tool, agent)
      // A same-name process-global tool is never a substitute for this scoped capability.
      if (definition && definition !== ctx.tools.get(tool)) pinned.set(tool, definition)
    }
    const earlier = pending.get(agent)
    if (earlier) for (const [tool, definition] of earlier) {
      if (pinned.get(tool) !== definition) throw Error(`WORKSPACE_TOOL_CHANGED: ${tool} changed during protected Agent admission`)
    }
    const missing = requiredTools.filter(tool => !pinned.has(tool))
    if (missing.length && !allowPending) throw Error(`WORKSPACE_GUARD_MISSING: required scoped tools are unavailable: ${missing.join(', ')}`)
    // Preset tools live in a generation layer, which the actual Agent inherits.
    // Restrict that Agent's inherited surface, not the generation's own layer.
    // Both the Agent and this plugin own removal of the exact restriction.
    // Truly agent-local tools installed by other agent/created listeners cannot be named in a mask
    // over inherited tools. Their identity is still pinned by the dispatch guard.
    const filtered = [...pinned.keys()].filter(tool => !agentLocalTools.includes(tool))
    if (!earlier) {
      const lift = agent.ctx.tools.restrict({allow: filtered})
      ctx.effect(() => lift)
      restrictions.set(agent, lift)
    }
    if (missing.length) { pending.set(agent, pinned); return }
    pending.delete(agent)
    records.set(agent, pinned)
  }
  ctx.on('agent/created', ({agent}) => { bind(agent, true) })
  function release(agent) {
    restrictions.get(agent)?.()
    restrictions.delete(agent)
    records.delete(agent)
    pending.delete(agent)
  }
  // This public event follows the completed recompose and precedes a first
  // model assembly. Exact generation membership also releases an old mask when
  // the user selects a different preset on the same blank Agent.
  ctx.on('agent-preset/selected', async sessionId => {
    const agent = ctx.agents.get(sessionId)
    if (!agent) return
    if (!belongsToComposition(agent)) return release(agent)
    // The departing preset's listener may run after ours on the same event.
    // Let it lift its own mask first. Dispatch remains unbound until admission.
    await Promise.resolve()
    if (active && ctx.agents.get(sessionId) === agent && belongsToComposition(agent)) bind(agent, true)
  })
  // Selecting a preset on an already-created blank Session recomposes it without
  // another agent/created event. Admit once before its first model step.
  ctx.on('agent/pre-step', async ({agent}, next) => { bind(agent); return await next() })
  ctx.on('agent/disposed', ({agent}) => { release(agent) })
  ctx.effect(() => () => { active = false; records = new WeakMap(); pending = new WeakMap(); restrictions = new WeakMap() })
}

export async function apply(ctx, config) {
  const {scopeOf, scopeChainOf} = await import('@deepseek-ai/dsh-scope')
  const composition = scopeOf(ctx)
  if (!composition) throw Error('workspace-guard must be mounted in an Agent preset scope')
  installGuard(ctx, config, agent => scopeChainOf(scopeOf(agent.ctx)).includes(composition))
}
