// Shared Markdown renderer for agent and workflow results (GFM tables, code, links).
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeHighlight from 'rehype-highlight'
import './ask-ai.css'

export function Markdown({ text, className = '' }: { text: string, className?: string }) {
  return <div className={`ask-markdown ${className}`}>
    <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]} skipHtml
      components={{
        img: ({ alt }) => <span>[Image: {alt || 'not loaded'}]</span>,
        a: ({ href, children }) => /^https?:\/\//.test(href ?? '')
          ? <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-indigo-300 underline decoration-indigo-500/40 underline-offset-2 hover:text-indigo-200">{children}</a>
          : <span className="text-indigo-300">{children}</span>,
        table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
      }}>
      {text}
    </ReactMarkdown>
  </div>
}
