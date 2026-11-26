// Presentational pieces of a conversation: messages, tool calls, approvals.
import { Badge, Button, type BadgeTone } from "@agentic/ui";
import Markdown, { type Components } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

import type { Citation, LiveRun, LiveToolCall } from "./run-state";

// Model output is untrusted. An image loads its URL with no click, so a prompt
// injected answer could leak conversation data in the query string (OWASP
// LLM10:2026, Secure Coding with AI section 12). Show images as plain links, and
// open links without passing the page as referrer.
const SAFE_COMPONENTS: Components = {
  img: ({ src, alt }) =>
    typeof src === "string" && src ? (
      <a href={src} target="_blank" rel="noopener noreferrer nofollow">
        {alt ? `Image: ${alt}` : "Image link"}
      </a>
    ) : null,
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  ),
};

export function MarkdownText({ children }: { children: string }) {
  return (
    <div className="prose-chat text-sm leading-relaxed">
      <Markdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeHighlight]}
        components={SAFE_COMPONENTS}
      >
        {children}
      </Markdown>
    </div>
  );
}

export function Bubble({
  role,
  children,
}: {
  role: "user" | "assistant";
  children: React.ReactNode;
}) {
  const mine = role === "user";
  return (
    <div className={mine ? "flex justify-end" : "flex justify-start"}>
      <div
        className={
          mine
            ? "bg-primary text-primary-foreground max-w-[85%] rounded-lg px-3 py-2 text-sm"
            : "border-border bg-surface max-w-[85%] rounded-lg border px-3 py-2"
        }
      >
        <span className="sr-only">{mine ? "You said:" : "Assistant said:"}</span>
        {children}
      </div>
    </div>
  );
}

const TOOL_TONES: Record<LiveToolCall["status"], BadgeTone> = {
  running: "info",
  awaiting_approval: "warning",
  completed: "success",
  failed: "danger",
  rejected: "danger",
};

export function ToolCallCard({
  call,
  onDecide,
  busy = false,
}: {
  call: LiveToolCall;
  onDecide?: (approvalId: string, decision: "approve" | "reject") => void;
  busy?: boolean;
}) {
  return (
    <section
      aria-label={`Tool call ${call.name}`}
      className="border-border bg-surface rounded-lg border p-3 text-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono font-medium">{call.name}</span>
        <Badge tone={TOOL_TONES[call.status]}>{call.status.replace("_", " ")}</Badge>
      </div>
      <details className="mt-2">
        <summary className="text-muted-foreground cursor-pointer">Input and result</summary>
        <pre tabIndex={0} className="bg-muted mt-2 overflow-x-auto rounded p-2 text-xs">
          {JSON.stringify(call.arguments, null, 2)}
        </pre>
        {call.result !== undefined && (
          <pre
            tabIndex={0}
            className="bg-muted mt-2 max-h-48 overflow-auto rounded p-2 text-xs whitespace-pre-wrap"
          >
            {call.result}
          </pre>
        )}
      </details>
      {call.status === "awaiting_approval" && call.approvalId && onDecide && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <span>This action needs your approval.</span>
          <Button size="sm" disabled={busy} onClick={() => onDecide(call.approvalId!, "approve")}>
            Approve
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => onDecide(call.approvalId!, "reject")}
          >
            Reject
          </Button>
        </div>
      )}
    </section>
  );
}

export function Citations({ citations }: { citations: Citation[] }) {
  if (citations.length === 0) return null;
  return (
    <section aria-label="Sources" className="border-border rounded-lg border p-3 text-sm">
      <h3 className="mb-1 font-medium">Sources</h3>
      <ol className="list-decimal space-y-1 pl-5">
        {citations.map((citation, index) => (
          <li key={`${citation.document_id}-${index}`}>
            <span className="font-medium">{citation.title}</span>
            {citation.quote && (
              <span className="text-muted-foreground"> — “{citation.quote.slice(0, 160)}”</span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

/** The in flight (or just finished) run at the bottom of a conversation. */
export function LiveRunView({
  run,
  onDecide,
  busy,
}: {
  run: LiveRun;
  onDecide: (approvalId: string, decision: "approve" | "reject") => void;
  busy: boolean;
}) {
  return (
    <div className="space-y-3" aria-live="polite">
      {run.toolCalls.map((call) => (
        <ToolCallCard key={call.id} call={call} onDecide={onDecide} busy={busy} />
      ))}
      {run.text && (
        <Bubble role="assistant">
          <MarkdownText>{run.text}</MarkdownText>
        </Bubble>
      )}
      <Citations citations={run.citations} />
      {run.status === "running" && !run.text && (
        <p className="text-muted-foreground text-sm">Working…</p>
      )}
      {run.status === "failed" && (
        <p role="alert" className="text-danger text-sm">
          The run failed: {run.error}
        </p>
      )}
      {run.status === "cancelled" && <p className="text-muted-foreground text-sm">Cancelled.</p>}
    </div>
  );
}
