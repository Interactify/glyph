import { describe, it, expect } from 'vitest'
import { githubReturn, githubReturnMessage } from './deepLink'

describe('githubReturn — the browser coming back from GitHub', () => {
  it('reads a connected owner', () => {
    expect(githubReturn('?github=connected&owner=ExampleOrg')).toEqual({ kind: 'connected', owner: 'ExampleOrg', reason: '' })
  })
  it('reads an error and its reason', () => {
    expect(githubReturn('?github=error&reason=expired')).toEqual({ kind: 'error', owner: '', reason: 'expired' })
  })
  it('ignores anything else', () => {
    expect(githubReturn('?project=p&session=s')).toBeNull()
    expect(githubReturn('?github=<script>')).toBeNull()
  })
  it('says what happened in plain words', () => {
    expect(githubReturnMessage({ kind: 'connected', owner: 'ExampleOrg', reason: '' })).toBe('GitHub connected for ExampleOrg')
    expect(githubReturnMessage({ kind: 'error', owner: '', reason: 'expired' }))
      .toBe('Connecting GitHub took too long or was started elsewhere — press Connect GitHub again')
    expect(githubReturnMessage({ kind: 'error', owner: '', reason: 'unknown-installation' }))
      .toBe('GitHub installed an app Glyph does not know — connect again from Repos')
    expect(githubReturnMessage({ kind: 'error', owner: '', reason: 'not-created' }))
      .toBe('GitHub did not hand the new app to Glyph — press Connect GitHub again')
  })
})
