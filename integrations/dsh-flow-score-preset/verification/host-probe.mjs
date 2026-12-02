import {randomUUID, timingSafeEqual} from 'node:crypto'

export const name = 'flow-score-local-verification'
export const inject = ['connection', 'typertGateway', 'agents', 'tools', 'llm', 'sandboxPolicy', 'permissionPresets', 'agentPresets', 'sessionPersistence', 'appExit']

export function apply(ctx) {
  const secret = Buffer.from(process.env.FLOW_VERIFY_SECRET ?? '')
  const cwd = process.env.FLOW_VERIFY_WORKSPACE
  if (secret.length !== 64 || !cwd) throw Error('Verification requires its own isolated host.')
  const provider = 'flow-verification'
  const model = 'tool-call-only'
  const metadata = {provider, id: model, name: model, contextWindow: 100000, maxOutputTokens: 2000}
  ctx.llm.registerAdapter([provider], {
    providerInfo: id => ({id, name: id}),
    providerRetryPolicy: () => undefined,
    imageRequestPricing: () => undefined,
    imageRequestTarget: (_provider, _model, input) => input,
    listModels: async () => [metadata],
    resolveModel: async () => metadata,
    prepareCall: async () => { throw Error('This verification invokes real tools and makes no model requests.') },
  })
  let sessionId
  const invoke = async (namespace, method, args, signal) => ctx.typertGateway.invoke({
    namespace, method, args, peer: ctx.connection.browserPeer, signal,
  })
  async function schemas(agent, signal) {
    const set = await ctx.tools.resolve({agent, signal})
    try {
      return ctx.tools.schemas(agent, set).map(item => item.name)
    } finally { set.dispose() }
  }
  function agent() {
    const value = ctx.agents.get(sessionId)
    if (!value) throw Error('Create the isolated verification session first.')
    return value
  }
  ctx.connection.fetch.register({
    path: '/api/flow-score-verification', methods: ['POST'], requestBody: 'buffered',
    async fetch(request) {
      const actual = Buffer.from(request.headers.get('x-verification') ?? '')
      if (actual.length !== secret.length || !timingSafeEqual(actual, secret)) {
        return Response.json({error: 'not_found'}, {status: 404})
      }
      try {
        const args = await request.json()
        let result
        if (args.action === 'create') {
          if (sessionId) throw Error('Only one verification session is permitted.')
          const roster = await invoke('agentPresets', 'list', {}, request.signal)
          const created = await invoke('session', 'create', {request: {cwd}}, request.signal)
          const data = created.value ?? created
          sessionId = data.sessionId
          if (!sessionId) throw Error('Unexpected session/create result: ' + JSON.stringify(created))
          result = {sessionId, roster, defaultFlowTool: Boolean(ctx.tools.get('flow_score', agent()))}
        } else if (args.action === 'select') {
          const selected = await invoke('agentPresets', 'select',
            {agentId: sessionId, agentPreset: 'flow-score-production'}, request.signal)
          result = {selected, tools: await schemas(agent(), request.signal),
            declaredPreset: ctx.agentPresets.presetForSession(agent().session),
            sandbox: ctx.sandboxPolicy.resolve({session: agent().session})?.mode,
            inheritedFlowTool: Boolean(ctx.tools.get('flow_score'))}
        } else if (args.action === 'permission') {
          await invoke('commands', 'execute', {agentId: sessionId, line: '/permission ' + args.preset, submittedAttachments: []}, request.signal)
          result = {sandbox: ctx.sandboxPolicy.resolve({session: agent().session}).mode}
        } else if (args.action === 'call') {
          const live = agent()
          const toolSet = await ctx.tools.resolve({agent: live, signal: request.signal})
          try {
            const batch = await live.ctx.tools.execute({agent: live, toolSet, signal: request.signal,
              calls: [{type: 'tool-call', id: randomUUID(), name: args.name, arguments: JSON.stringify(args.arguments)}]})
            result = {sessionId, result: batch.results[0].result}
          } finally { toolSet.dispose() }
        } else if (args.action === 'exit') {
          await ctx.sessionPersistence.flush()
          setTimeout(() => ctx.appExit(0), 100).unref()
          result = {closing: true}
        } else if (args.action === 'ready') {
          result = {services: ['agentPresets', 'tools', 'sandboxPolicy'].every(key => !!ctx.get(key))}
        } else throw Error('Unknown verification action')
        return Response.json({result}, {headers: {'cache-control': 'no-store'}})
      } catch (error) {
        return Response.json({error: error.message}, {status: 500})
      }
    },
  })
}