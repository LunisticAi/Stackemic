import { describe, expect, it } from 'vitest'

import { selectInitialNodeId } from '../src/endpointSelection'
import { getDemoArtifact } from '../src/mockArtifacts'
import { buildNavigationTree } from '../src/navigationTree'

describe('node selection', () => {
  it('prefers the richest stack from the production navigation shape', () => {
    const nodes = buildNavigationTree(getDemoArtifact('exhaustive'))
    const expected = [...nodes].sort((left, right) => {
      const richness = right.endpointCount + right.modelCount - left.endpointCount - left.modelCount
      return richness || left.id.localeCompare(right.id)
    })[0]

    const selected = selectInitialNodeId(nodes)

    expect(selected).toBe(expected?.id)
  })

  it('falls back deterministically when richness ties', () => {
    const nodes = buildNavigationTree(getDemoArtifact('exhaustive'))
      .slice(0, 2)
      .map((node) => ({ ...node, endpointCount: 2, modelCount: 2 }))
      .sort((left, right) => right.id.localeCompare(left.id))

    const selected = selectInitialNodeId(nodes)

    expect(selected).toBe([...nodes].sort((left, right) => left.id.localeCompare(right.id))[0]?.id)
  })
})
