import type { PluginContext } from '@hermes/plugin-sdk'
import type { ElementType, MouseEvent } from 'react'
import { openExternalUrl } from '../api/host'
import { parseInlineMarkdown, parseMarkdownBlocks } from '../pure/markdown'

function renderInline(text: string, ctx: PluginContext) {
  return parseInlineMarkdown(text).map((t, i) => {
    if (t.type === 'code') return <code key={i}>{t.text}</code>
    if (t.type === 'strong') return <strong key={i}>{t.text}</strong>
    if (t.type === 'em') return <em key={i}>{t.text}</em>
    if (t.type === 'link' && typeof t.href === 'string') {
      const href = t.href
      return <a key={i} href={href} target="_blank" rel="noopener noreferrer" onClick={(e: MouseEvent<HTMLAnchorElement>) => {
          e?.preventDefault?.()
          openExternalUrl(ctx, href)
        }}>
        {t.text}
      </a>
    }
    return t.text
  })
}

// Markdown as plain React elements: text is always a child string, never markup.
export function renderMarkdown(src: string | null | undefined, ctx: PluginContext) {
  return parseMarkdownBlocks(src).map((b, i) => {
    if (b.type === 'heading') {
      const Heading = `h${b.level}` as ElementType
      return <Heading key={i}>{renderInline(b.text, ctx)}</Heading>
    }
    if (b.type === 'code') return <pre key={i} data-lang={b.lang || undefined}><code>{b.text}</code></pre>
    if (b.type === 'quote') return <blockquote key={i}><p>{renderInline(b.text, ctx)}</p></blockquote>
    if (b.type === 'rule') return <hr key={i} />
    if (b.type === 'list') {
      const List = b.ordered ? 'ol' : 'ul'
      return <List key={i}>{b.items.map((it: string, j: number) => <li key={j}>{renderInline(it, ctx)}</li>)}</List>
    }
    if (b.type === 'table') {
      return <div key={i} className="fc-md-table">
        <table>
          <thead><tr>{b.head.map((c: string, j: number) => <th key={j}>{renderInline(c, ctx)}</th>)}</tr></thead>
          <tbody>
            {b.rows.map((r: string[], k: number) => <tr key={k}>{r.map((c: string, j: number) => <td key={j}>{renderInline(c, ctx)}</td>)}</tr>)}
          </tbody>
        </table>
      </div>
    }
    return <p key={i}>{renderInline(b.text, ctx)}</p>
  })
}
