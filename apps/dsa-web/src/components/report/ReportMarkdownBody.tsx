import type React from 'react';
import type { Root, RootContent } from 'mdast';
import Markdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

// Adapt only legacy report tags; code nodes stay literal and arbitrary HTML stays disabled.
function remarkLegacyReportFont() {
  return (tree: Root) => {
    const visit = (node: Root | RootContent): void => {
      if (node.type === 'html' && /^(?:<font color=["']#e03131["']>|<\/font>)$/i.test(node.value)) {
        node.value = '';
      }
      if (node.type === 'html') {
        node.value = node.value.replace(/^\s*<\/?details>\s*$/gm, '').replace(/<summary>([^<>]*)<\/summary>/g, '$1').replace(/^\s*<!-- dim:[a-z_]+ -->\s*$/gm, '');
      }
      if ('children' in node) node.children.forEach(visit);
    };
    visit(tree);
  };
}

interface ReportMarkdownBodyProps {
  content: string;
  className?: string;
  testId?: string;
  /** 可选链接可用性谓词：返回 true 的锚点降级为纯文本子节点（不渲染 <a>）。
   * 允许的链接保留 ReactMarkdown 传入的全部锚点属性（title/id/aria/GFM
   * data-* 等，node 元数据除外）；每个链接节点独立判断，同一行的其它链接、
   * 正文与代码不受影响；不提供时全部链接照常渲染，其他消费者行为不变。 */
  isLinkUnavailable?: (href: string | undefined) => boolean;
}

export const ReportMarkdownBody: React.FC<ReportMarkdownBodyProps> = ({
  content,
  className = '',
  testId,
  isLinkUnavailable,
}) => {
  const components: Components | undefined = isLinkUnavailable
    ? {
        a: ({ node, children, ...props }) => {
          void node; // ReactMarkdown 元数据不传给 DOM
          return props.href && isLinkUnavailable(props.href) ? (
            <span>{children}</span>
          ) : (
            <a {...props}>{children}</a>
          );
        },
      }
    : undefined;
  return (
    <div
      data-testid={testId}
      className={`home-markdown-prose prose prose-invert prose-sm max-w-none
        prose-headings:text-foreground prose-headings:font-semibold prose-headings:mt-4 prose-headings:mb-2
        prose-h1:text-xl
        prose-h2:text-lg
        prose-h3:text-base
        prose-p:leading-relaxed prose-p:mb-3 prose-p:last:mb-0
        prose-strong:text-foreground prose-strong:font-semibold
        prose-ul:my-2 prose-ol:my-2 prose-li:my-1
        prose-code:px-1.5 prose-code:py-0.5 prose-code:rounded prose-code:before:content-none prose-code:after:content-none
        prose-pre:border
        prose-table:border-collapse
        prose-hr:my-4
        prose-a:no-underline hover:prose-a:underline
        prose-blockquote:text-secondary-text
        whitespace-pre-line break-words
        ${className}
      `}
    >
      <Markdown remarkPlugins={[remarkGfm, remarkLegacyReportFont]} components={components}>
        {content}
      </Markdown>
    </div>
  );
};
