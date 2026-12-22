"use client";

import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { safeUrl } from "@/components/assistant/markdown";
import { EvidenceCard } from "@/components/kb/evidence-card";
import { evidenceBlocks, MARKER_PATTERN } from "@/lib/kb/evidence";
import { cn } from "@/lib/utils";

/**
 * An entry's body: Markdown drawn with the chat's safety rules (HTML stays text, no image, only http and https links),
 * its evidence blocks as server output cards and its markers as chips. The body is split with `evidenceBlocks`, the
 * parser the backend's is pinned to, so a card holds exactly the text the backend calls evidence.
 */

type Part = { kind: "markdown"; text: string } | { kind: "evidence"; label: string; text: string };

/** The body as its Markdown parts and its evidence blocks, in order. */
function partsOf(body: string): Part[] {
  const lines = body.split("\n");
  const parts: Part[] = [];
  let next = 0;
  for (const block of evidenceBlocks(body)) {
    if (block.startLine > next) parts.push({ kind: "markdown", text: lines.slice(next, block.startLine).join("\n") });
    parts.push({ kind: "evidence", label: block.label, text: block.text });
    next = block.endLine + 1;
  }
  if (next < lines.length) parts.push({ kind: "markdown", text: lines.slice(next).join("\n") });
  return parts;
}

type MdNode = { type: string; value?: string; children?: MdNode[]; data?: Record<string, unknown> };

const MARKER_CHIP = { dataMarker: true, className: ["rounded", "bg-surface-2", "px-1", "font-mono", "text-xs"] };

/** A text node split around its markers; each marker becomes a chip. */
function splitMarkers(value: string): MdNode[] {
  const nodes: MdNode[] = [];
  let last = 0;
  for (const match of value.matchAll(MARKER_PATTERN)) {
    const start = match.index;
    if (start > last) nodes.push({ type: "text", value: value.slice(last, start) });
    nodes.push({ type: "text", value: match[0], data: { hName: "span", hProperties: MARKER_CHIP } });
    last = start + match[0].length;
  }
  if (last < value.length) nodes.push({ type: "text", value: value.slice(last) });
  return nodes;
}

function markMarkers(node: MdNode): void {
  if (!node.children) return;
  node.children = node.children.flatMap((child) => {
    if (child.type === "text" && child.value !== undefined) return splitMarkers(child.value);
    markMarkers(child);
    return [child];
  });
}

/** The remark plugin that draws markers as chips. Code keeps them as plain text. */
function remarkMarkers() {
  return markMarkers;
}

const COMPONENTS: Components = {
  a: ({ href, children }) =>
    href ? (
      <a href={href} target="_blank" rel="noreferrer noopener" className="text-cyan-ink underline underline-offset-4">
        {children}
      </a>
    ) : (
      <span>{children}</span>
    ),
  p: ({ children }) => <p className="my-2 first:mt-0 last:mb-0">{children}</p>,
  ul: ({ children }) => <ul className="my-2 list-disc pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="my-2 list-decimal pl-5">{children}</ol>,
  h1: ({ children }) => <h1 className="mt-4 mb-2 text-xl font-semibold">{children}</h1>,
  h2: ({ children }) => <h2 className="mt-4 mb-2 text-lg font-semibold">{children}</h2>,
  h3: ({ children }) => <h3 className="mt-3 mb-1 text-base font-semibold">{children}</h3>,
  pre: ({ children }) => (
    <pre className="my-2 overflow-x-auto rounded-md border border-line bg-surface-2 p-2 font-mono text-xs">
      {children}
    </pre>
  ),
  code: ({ className, children }) => <code className={cn("font-mono text-[0.9em]", className)}>{children}</code>,
  table: ({ children }) => (
    <div className="my-2 overflow-x-auto">
      <table className="w-full border-collapse text-xs">{children}</table>
    </div>
  ),
  th: ({ children }) => <th className="border border-line px-2 py-1 text-left font-semibold">{children}</th>,
  td: ({ children }) => <td className="border border-line px-2 py-1">{children}</td>,
  blockquote: ({ children }) => (
    <blockquote className="my-2 border-l-2 border-line pl-3 text-muted-foreground">{children}</blockquote>
  ),
};

export function EntryBody({ text, className }: { text: string; className?: string }) {
  return (
    <div className={cn("text-sm leading-relaxed break-words", className)}>
      {partsOf(text).map((part, i) =>
        part.kind === "evidence" ? (
          <EvidenceCard key={i} label={part.label} text={part.text} />
        ) : (
          <ReactMarkdown
            key={i}
            remarkPlugins={[remarkGfm, remarkMarkers]}
            disallowedElements={["img"]}
            unwrapDisallowed
            urlTransform={safeUrl}
            components={COMPONENTS}
          >
            {part.text}
          </ReactMarkdown>
        ),
      )}
    </div>
  );
}
