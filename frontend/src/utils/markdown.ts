/**
 * Adapted from Exameow frontend/src/utils/markdown.ts (Apache-2.0, spec 2.2):
 * Raw HTML disabled (`html: false`), math substituted with placeholders before DOMPurify,
 * then rendered via KaTeX (`trust: false`) so MathML is never stripped or exploited.
 */
import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'
import katex from 'katex'

interface PendingMath {
  tex: string
  display: boolean
}

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
})

function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function renderTex(source: string, displayMode: boolean): string {
  if (!source.trim()) return ''
  try {
    return katex.renderToString(source, {
      displayMode,
      throwOnError: false,
      strict: 'ignore',
      trust: false,
    })
  } catch {
    return `<span class="katex-error">${escapeHtml(source)}</span>`
  }
}

function extractMathPlaceholders(text: string, pending: PendingMath[]): string {
  // Block math $$...$$ and \[...\]
  let out = text.replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]/g, (_m, g1, g2) => {
    const idx = pending.push({ tex: (g1 ?? g2 ?? '').trim(), display: true }) - 1
    return `@@KFMATH_BLOCK_${idx}@@`
  })
  // Inline math $...$ and \(...\)
  out = out.replace(/(?<!\$)\$(?!\$)([^\n$]+?)\$(?!\$)|\\\(([\s\S]+?)\\\)/g, (_m, g1, g2) => {
    const idx = pending.push({ tex: (g1 ?? g2 ?? '').trim(), display: false }) - 1
    return `@@KFMATH_INLINE_${idx}@@`
  })
  return out
}

function injectMathPlaceholders(sanitized: string, pending: PendingMath[]): string {
  return sanitized.replace(/@@KFMATH_(BLOCK|INLINE)_(\d+)@@/g, (_m, kind: string, rawIdx: string) => {
    const item = pending[Number(rawIdx)]
    if (!item) return ''
    const rendered = renderTex(item.tex, kind === 'BLOCK')
    return kind === 'BLOCK' ? `<span class="md-math-block">${rendered}</span>` : rendered
  })
}

export function renderMarkdown(text: string): string {
  if (!text) return ''
  const pending: PendingMath[] = []
  const prepared = extractMathPlaceholders(text, pending)
  const rawHtml = md.render(prepared)
  const clean = DOMPurify.sanitize(rawHtml, { USE_PROFILES: { html: true } })
  return injectMathPlaceholders(clean, pending)
}

export function renderInlineMarkdown(text: string): string {
  if (!text) return ''
  const pending: PendingMath[] = []
  const prepared = extractMathPlaceholders(text, pending)
  const rawHtml = md.renderInline(prepared)
  const clean = DOMPurify.sanitize(rawHtml, { USE_PROFILES: { html: true } })
  return injectMathPlaceholders(clean, pending)
}
