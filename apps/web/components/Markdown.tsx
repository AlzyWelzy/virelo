// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { isValidElement, memo, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { CopyButton } from "./ui";

function textOf(node: ReactNode): string {
  if (node === null || node === undefined || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children);
  return "";
}

function CodeBlock({ children }: { children?: ReactNode }) {
  // react-markdown renders fenced code as <pre><code class="language-x">…</code></pre>.
  const child = Array.isArray(children) ? children[0] : children;
  const className = isValidElement<{ className?: string }>(child) ? (child.props.className ?? "") : "";
  const lang = /language-([\w+#.-]+)/.exec(className)?.[1] ?? "";
  const code = textOf(children).replace(/\n$/, "");
  return (
    <div className="code-block">
      <div className="code-block-head">
        <span className="font-mono">{lang || "code"}</span>
        <CopyButton text={code} label="Copy code" className="btn btn-ghost btn-sm" />
      </div>
      <pre>{children}</pre>
    </div>
  );
}

// Only this server's own files (generated media the agent created) are shown inline; they are same-origin and
// access-checked. Everything else stays a plain link, so model output can never load a remote resource.
const LOCAL_ASSET = /^\/api\/assets\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\/content$/;

const components: Components = {
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  a: ({ href, children }) => {
    if (typeof href === "string" && LOCAL_ASSET.test(href)) {
      const name = textOf(children).toLowerCase();
      if (/\.(wav|mp3|ogg|flac|m4a)$/.test(name)) {
        return (
          <span className="my-2 block">
            <audio controls preload="metadata" src={href} className="w-full max-w-md" aria-label={textOf(children)} />
          </span>
        );
      }
      if (/\.(mp4|webm|mov)$/.test(name)) {
        return (
          <span className="my-2 block">
            <video controls preload="metadata" src={href} className="max-h-96 w-full max-w-xl rounded-lg bg-black" aria-label={textOf(children)} />
          </span>
        );
      }
      return <a href={href}>{children}</a>;
    }
    return (
      <a href={href} target="_blank" rel="noopener noreferrer nofollow">
        {children}
      </a>
    );
  },
  img: ({ src, alt }) => {
    if (typeof src === "string" && LOCAL_ASSET.test(src)) {
      return (
        <a href={src} target="_blank" rel="noopener">
          <img src={src} alt={alt || "Generated image"} loading="lazy" className="my-2 max-h-96 max-w-full rounded-lg border border-border" />
        </a>
      );
    }
    // Model output never loads remote images: show them as links instead.
    return typeof src === "string" && src ? (
      <a href={src} target="_blank" rel="noopener noreferrer nofollow">
        {alt || src}
      </a>
    ) : null;
  },
};

/** Renders model output as Markdown. Raw HTML is never rendered (skipHtml). */
export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="prose">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components} skipHtml>
        {text}
      </ReactMarkdown>
    </div>
  );
});
