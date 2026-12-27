import {randomUUID, timingSafeEqual} from 'node:crypto'

export const name = 'flow-score-install-verification'
export const inject = ['connection', 'typertGateway', 'agents', 'tools', 'llm', 'sandboxPolicy',
  'permissionPresets', 'agentPresets', 'sessionController', 'sessionPersistence', 'appExit']

export function apply(ctx) {
  const secret = Buffer.from(process.env.FLOW_VERIFY_SECRET ?? '')
  const cwd = process.env.FLOW_VERIFY_WORKSPACE
  if (secret.length !== 64 || !cwd) throw Error('Verification requires an isolated host.')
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
    prepareCall: async () => { throw Error('This fixture invokes real tools without model requests.') },
  })

  let sessionId
  const invoke = (namespace, method, args, signal) => ctx.typertGateway.invoke({
    namespace, method, args, peer: ctx.connection.browserPeer, signal,
  })
  function agent() {
    const value = ctx.agents.get(sessionId)
    if (!value) throw Error('Create or reopen a verification session first.')
    return value
  }
  function resolveTools(live, signal) {
    const {provider, model} = live.options
    return ctx.tools.resolve({agent: live, modelSelection: {provider, model}, signal})
  }
  async function surface(signal) {
    const live = agent()
    const set = await resolveTools(live, signal)
    try {
      const root = ctx.tools.get('flow_score')
      const member = ctx.tools.get('flow_score', live)
      const flow = ctx.tools.schemas(live, set).find(item => item.name === 'flow_score')
      const request = (flow?.parameters ?? flow?.inputSchema)?.properties?.request?.properties
      const operationNames = [...new Set(JSON.stringify(flow ?? {}).match(/gen3-[a-z]+/g) || [])].sort()
      return {sessionId, declaredPreset: ctx.agentPresets.presetForSession(live.session),
        sandbox: ctx.sandboxPolicy.resolve({session: live.session})?.mode,
        tools: ctx.tools.schemas(live, set).map(item => item.name), operationNames,
        rankBackends: request?.scoring_backend?.enum ?? [],
        proposalBackends: request?.options?.properties?.scoring_backend?.enum ?? [],
        rootFlowTool: Boolean(root), memberFlowTool: Boolean(member), usesRootTool: Boolean(member && member === root)}
    } finally { set.dispose() }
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
        const signal = request.signal
        let result
        if (args.action === 'create') {
          const created = await invoke('session', 'create', {request: {cwd}}, signal)
          sessionId = (created.value ?? created).sessionId
          if (!sessionId) throw Error('Unexpected session/create result: ' + JSON.stringify(created))
          result = await surface(signal)
        } else if (args.action === 'reopen') {
          const found = await ctx.sessionController.resolveAgent(args.sessionId)
          if ('error' in found) throw found.error
          if (found.agent.session.header.cwd !== cwd) throw Error('Session belongs to another workspace.')
          sessionId = args.sessionId
          result = await surface(signal)
        } else if (args.action === 'select') {
          await invoke('agentPresets', 'select', {agentId: sessionId, agentPreset: args.preset}, signal)
          result = await surface(signal)
        } else if (args.action === 'permission') {
          await invoke('commands', 'execute', {agentId: sessionId, line: '/permission ' + args.preset, submittedAttachments: []}, signal)
          result = await surface(signal)
        } else if (args.action === 'call') {
          const live = agent()
          const toolSet = await resolveTools(live, signal)
          try {
            const batch = await live.ctx.tools.execute({agent: live, toolSet, signal,
              calls: [{type: 'tool-call', id: randomUUID(), name: args.name, arguments: JSON.stringify(args.arguments)}]})
            result = {sessionId, output: batch.results[0].result}
          } finally { toolSet.dispose() }
        } else if (args.action === 'exit') {
          await ctx.sessionPersistence.flush()
          setTimeout(() => ctx.appExit(0), 100).unref()
          result = {closing: true}
        } else throw Error('Unknown verification action')
        return Response.json({result}, {headers: {'cache-control': 'no-store'}})
      } catch (error) {
        return Response.json({error: error.message}, {status: 500})
      }
    },
  })
}
