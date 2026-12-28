import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { HighlightedCodeBlock } from '../src/components/HighlightedCodeBlock'

describe('HighlightedCodeBlock', () => {
  it('renders Prism token spans for JavaScript code', () => {
    const html = renderToStaticMarkup(
      <HighlightedCodeBlock
        code={'import { Billing } from \'stackemic\'\nawait Billing.create({ total: 1 })'}
        language="javascript"
      />,
    )

    expect(html).toContain('language-javascript')
    expect(html).toContain('token keyword')
    expect(html).toContain('token string')
    expect(html).toContain('token function')
  })

  it('enhances Python stack snippets with namespace and method-call tokens', () => {
    const html = renderToStaticMarkup(
      <HighlightedCodeBlock
        code={
          'from demo.stacks.conversation_stack import Conversation\n\nConversation.create(conversation_id=str, run_metadata=dict[str, str])'
        }
        language="python"
      />,
    )

    expect(html).toContain('language-python')
    expect(html).toContain('token namespace')
    expect(html).toContain('token class-name')
    expect(html).toContain('token function')
    expect(html).toContain('demo')
    expect(html).toContain('Conversation')
    expect(html).toContain('create')
  })

  it('escapes plain text when no grammar is requested', () => {
    const html = renderToStaticMarkup(
      <HighlightedCodeBlock code={'<failed> & raw'} language="text" />,
    )

    expect(html).toContain('language-text')
    expect(html).toContain('&lt;failed&gt; &amp; raw')
    expect(html).not.toContain('token keyword')
  })
})
