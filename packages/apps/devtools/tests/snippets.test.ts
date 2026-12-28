import { describe, expect, it } from 'vitest'

import { getDemoArtifact } from '../src/mockArtifacts'

describe('endpoint snippet rendering contract', () => {
  it('uses model-backed snippets for user endpoint', () => {
    const artifact = getDemoArtifact('exhaustive')
    const endpoint = artifact.endpoints['User.get_user']

    expect(endpoint.snippets.javascript).toContain('import { User } from \'stackemic\'')
    expect(endpoint.snippets.javascript).toContain('await User.get({ user_id: string });')
    expect(endpoint.snippets.python).toContain('from demo_exhaustive import User')
    expect(endpoint.snippets.python).toContain('User.get(user_id=str)')
    expect(endpoint.snippets.javascript).not.toContain('stackemic.client.request')
  })

  it('emits only the explicit authored collection endpoint snippet', () => {
    const artifact = getDemoArtifact('exhaustive')
    const endpoint = artifact.endpoints['Billing.bulk_create_invoice']

    expect(endpoint.snippets.javascript).toContain(
      'await Billing.bulk_create({ items: [{ total: number }] });',
    )
    expect(endpoint.snippets.python).toContain("Billing.bulk_create(items=[{'total': float}])")
    expect(endpoint.snippets.javascript).not.toContain('Billing.create(')
    expect(endpoint.snippets.python).not.toContain('Billing.create(')
  })

  it('emits only the explicit authored stream endpoint snippet', () => {
    const artifact = getDemoArtifact('exhaustive')
    const endpoint = artifact.endpoints['Billing.stream_invoices']

    expect(endpoint.snippets.javascript).toContain('await Billing.stream_list({ cursor: string });')
    expect(endpoint.snippets.python).toContain('Billing.stream_list(cursor=str)')
    expect(endpoint.snippets.javascript).not.toContain('Billing.list(')
    expect(endpoint.snippets.python).not.toContain('Billing.list(')
  })

  it('falls back to explicit transport snippets when no related stack methods exist', () => {
    const artifact = getDemoArtifact('exhaustive')
    const endpoint = artifact.endpoints['Diagnostics.ping']

    expect(endpoint.stack_id).toBe('demo_exhaustive:Diagnostics')
    expect(endpoint.method_name).toBe('ping')
    expect(endpoint.model_id).toBe('demo_exhaustive:Diagnostics')
    expect(endpoint.snippets.javascript).toContain("import { stackemic } from 'stackemic'")
    expect(endpoint.snippets.python).toContain('requests.request(\'GET\', \'/api/diagnostics/ping\'')
  })
})
