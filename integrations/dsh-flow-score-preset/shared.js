import {installWorkspace} from './workspace.js'

export const name = 'flow-score-shared'
export const inject = ['tools', 'sandboxPolicy']

export function apply(ctx, config = {}) {
  installWorkspace(ctx, config, {shared: true})
}
