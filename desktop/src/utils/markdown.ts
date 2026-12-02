import * as MarkdownItModule from 'markdown-it'
import type MarkdownIt from 'markdown-it'

const MarkdownItConstructor = (
  (MarkdownItModule as unknown as { default?: typeof MarkdownIt }).default
  ?? (MarkdownItModule as unknown as typeof MarkdownIt)
)

const markdown = new MarkdownItConstructor({ html: false, breaks: true })
markdown.renderer.rules.link_open = () => ''
markdown.renderer.rules.link_close = () => ''
markdown.renderer.rules.image = (tokens, index, options, env, renderer) =>
  markdown.utils.escapeHtml(renderer.renderInlineAsText(tokens[index].children ?? [], options, env))

export function renderPromptMarkdown(source: string): string {
  return markdown.render(source)
}
