import {fileURLToPath} from 'node:url'
import * as SkillFilesystem from '@deepseek-ai/dsh-skill-filesystem'

export const name = 'flow-score-production-skills'
export function apply(ctx) {
  ctx.plugin(SkillFilesystem, {
    providerName: 'filesystem-flow-score-production',
    includeDefaultRoots: false,
    customSkillDirs: [fileURLToPath(new URL('./skills/', import.meta.url))],
  })
}