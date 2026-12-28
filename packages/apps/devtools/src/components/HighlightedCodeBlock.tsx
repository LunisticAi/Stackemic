import Prism from 'prismjs'
import 'prismjs/components/prism-clike'
import 'prismjs/components/prism-javascript'
import 'prismjs/components/prism-json'
import 'prismjs/components/prism-python'

type HighlightedLanguage = 'javascript' | 'json' | 'python' | 'text'

type HighlightedCodeBlockProps = {
  code: string
  language: HighlightedLanguage
  className?: string
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function enhancePythonHighlighting(markup: string): string {
  return markup
    .replace(
      /(<span class="token keyword">from<\/span>\s+)([^\n]+?)(\s+<span class="token keyword">import<\/span>)/g,
      '$1<span class="token namespace">$2</span>$3',
    )
    .replace(
      /(<span class="token keyword">import<\/span>\s+)([A-Z][\w]*(?:\s*,\s*[A-Z][\w]*)*)/g,
      (_, prefix: string, names: string) =>
        `${prefix}${names.replace(/[A-Z][\w]*/g, '<span class="token class-name">$&</span>')}`,
    )
    .replace(
      /(^|\n)([A-Z][\w]*)(?=<span class="token punctuation">\.<\/span>[a-z_][\w]*<span class="token punctuation">\(<\/span>)/gm,
      '$1<span class="token class-name">$2</span>',
    )
    .replace(
      /(<span class="token punctuation">\.<\/span>)([a-z_][\w]*)(?=<span class="token punctuation">\(<\/span>)/g,
      '$1<span class="token function">$2</span>',
    )
    .replace(
      /(<span class="token punctuation">(?:\[|,)<\/span>\s*)([A-Z][\w]*)(?=\s*(?:<span class="token punctuation">,<\/span>|<span class="token punctuation">\]<\/span>))/g,
      '$1<span class="token class-name">$2</span>',
    )
}

function highlight(code: string, language: HighlightedLanguage): string {
  if (language === 'text') return escapeHtml(code)
  const grammar = Prism.languages[language]
  if (!grammar) return escapeHtml(code)
  const highlighted = Prism.highlight(code, grammar, language)
  return language === 'python'
    ? enhancePythonHighlighting(highlighted)
    : highlighted
}

export function HighlightedCodeBlock(props: HighlightedCodeBlockProps) {
  const highlighted = highlight(props.code, props.language)

  return (
    <pre className={`code-block ${props.className || ''}`.trim()}>
      <code
        className={`language-${props.language} block min-w-full font-mono`}
        dangerouslySetInnerHTML={{ __html: highlighted }}
      />
    </pre>
  )
}
