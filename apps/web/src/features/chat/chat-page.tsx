// Thread list and conversation, with token streaming over SSE.
import {
  cancelRun,
  createRun,
  createThread,
  decideApproval,
  deleteThread,
  listMessages,
  listRuns,
  listThreads,
  problemMessage,
  subscribeRunEvents,
  type MessageOut,
} from "@agentic/api-client";
import { Button, Spinner, Textarea, toast } from "@agentic/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";

import { Empty, ErrorNote } from "../../components/shell";
import { unwrap } from "../../lib/session";
import { initialRun, reduceRun, type LiveRun } from "./run-state";
import { Bubble, LiveRunView, MarkdownText, ToolCallCard } from "./run-view";

const AGENT = "research-assistant";
const ACTIVE = new Set(["queued", "running", "awaiting_approval"]);

type LiveAction =
  | { kind: "start"; runId: string }
  | { kind: "event"; event: Parameters<typeof reduceRun>[1] }
  | { kind: "clear" };

function liveReducer(state: LiveRun | null, action: LiveAction): LiveRun | null {
  if (action.kind === "start") return initialRun(action.runId);
  if (action.kind === "clear") return null;
  return state ? reduceRun(state, action.event) : state;
}

/** Subscribe to a run's events; refresh the persisted thread when it settles. */
function useLiveRun(threadId: string | undefined) {
  const queryClient = useQueryClient();
  const [live, dispatch] = useReducer(liveReducer, null);
  const abort = useRef<AbortController | null>(null);

  function follow(runId: string) {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    dispatch({ kind: "start", runId });
    void subscribeRunEvents(runId, {
      signal: controller.signal,
      onEvent: (event) => dispatch({ kind: "event", event }),
      onError: (error) => console.warn("run stream interrupted", error),
    }).then(() => {
      if (!controller.signal.aborted) {
        void queryClient.invalidateQueries({ queryKey: ["messages", threadId] });
      }
    });
  }

  useEffect(() => {
    dispatch({ kind: "clear" });
    return () => abort.current?.abort();
  }, [threadId]);

  return { live, follow };
}

function ThreadList({ activeId }: { activeId?: string }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const threads = useQuery({
    queryKey: ["threads"],
    queryFn: () => unwrap(listThreads({ query: { limit: 50 }, throwOnError: true })),
  });
  const create = useMutation({
    mutationFn: () => unwrap(createThread({ body: { agent: AGENT }, throwOnError: true })),
    onSuccess: async (thread) => {
      await queryClient.invalidateQueries({ queryKey: ["threads"] });
      await navigate({ to: "/threads/$threadId", params: { threadId: thread.id } });
    },
    onError: (error) => toast.error(problemMessage(error)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteThread({ path: { thread_id: id }, throwOnError: true }),
    onSuccess: async (_data, id) => {
      await queryClient.invalidateQueries({ queryKey: ["threads"] });
      if (id === activeId) await navigate({ to: "/" });
    },
    onError: (error) => toast.error(problemMessage(error)),
  });

  return (
    <aside
      aria-label="Conversations"
      className="border-border bg-surface flex max-h-48 shrink-0 flex-col border-b md:max-h-none md:w-72 md:border-r md:border-b-0"
    >
      <div className="p-3">
        <Button className="w-full" disabled={create.isPending} onClick={() => create.mutate()}>
          New conversation
        </Button>
      </div>
      <nav className="min-h-0 flex-1 overflow-auto px-2 pb-2">
        {threads.isPending && <Spinner />}
        {threads.isError && <ErrorNote>{problemMessage(threads.error)}</ErrorNote>}
        {threads.data?.items.length === 0 && <Empty>No conversations yet.</Empty>}
        <ul className="space-y-1">
          {threads.data?.items.map((thread) => (
            <li key={thread.id} className="group flex items-center gap-1">
              <Link
                to="/threads/$threadId"
                params={{ threadId: thread.id }}
                className="hover:bg-muted min-w-0 flex-1 truncate rounded-md px-3 py-2 text-sm"
                activeProps={{ className: "bg-muted font-medium", "aria-current": "page" }}
              >
                {thread.title}
              </Link>
              <Button
                variant="ghost"
                size="sm"
                aria-label={`Delete conversation ${thread.title}`}
                onClick={() => remove.mutate(thread.id)}
              >
                ×
              </Button>
            </li>
          ))}
        </ul>
      </nav>
    </aside>
  );
}

/** Persisted history: user and assistant turns, with tool calls folded in. */
function History({ messages }: { messages: MessageOut[] }) {
  const results = new Map(
    messages.filter((m) => m.role === "tool").map((m) => [m.tool_call_id, m.content]),
  );
  return (
    <>
      {messages.map((message) => {
        if (message.role === "user") {
          return (
            <Bubble key={message.id} role="user">
              <p className="whitespace-pre-wrap">{message.content}</p>
            </Bubble>
          );
        }
        if (message.role !== "assistant") return null;
        return (
          <div key={message.id} className="space-y-3">
            {(message.tool_calls ?? []).map((call) => (
              <ToolCallCard
                key={call.id}
                call={{
                  id: call.id,
                  name: call.name,
                  arguments: call.arguments,
                  status: "completed",
                  result: results.get(call.id),
                }}
              />
            ))}
            {message.content && (
              <Bubble role="assistant">
                <MarkdownText>{message.content}</MarkdownText>
                {message.run_id && (
                  <Link
                    to="/runs/$runId"
                    params={{ runId: message.run_id }}
                    className="text-primary mt-1 inline-block text-xs underline"
                  >
                    View trace
                  </Link>
                )}
              </Bubble>
            )}
          </div>
        );
      })}
    </>
  );
}

function Conversation({ threadId }: { threadId: string }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState("");
  const [optimistic, setOptimistic] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const { live, follow } = useLiveRun(threadId);

  const messages = useQuery({
    queryKey: ["messages", threadId],
    queryFn: () => unwrap(listMessages({ path: { thread_id: threadId }, throwOnError: true })),
  });
  // If the page is opened while a run is active (or paused), attach to it.
  const latest = useQuery({
    queryKey: ["latest-run", threadId],
    queryFn: () =>
      unwrap(listRuns({ path: { thread_id: threadId }, query: { limit: 1 }, throwOnError: true })),
  });
  const latestRun = latest.data?.items[0];
  useEffect(() => {
    if (latestRun && ACTIVE.has(latestRun.status) && live?.runId !== latestRun.id) {
      follow(latestRun.id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- attach once per run id
  }, [latestRun?.id, latestRun?.status]);

  const send = useMutation({
    mutationFn: (content: string) =>
      unwrap(
        createRun({
          path: { thread_id: threadId },
          body: { content },
          headers: { "Idempotency-Key": crypto.randomUUID() },
          throwOnError: true,
        }),
      ),
    onMutate: (content) => setOptimistic(content), // show the message immediately
    onSuccess: async (run) => {
      follow(run.id);
      await queryClient.invalidateQueries({ queryKey: ["messages", threadId] });
      await queryClient.invalidateQueries({ queryKey: ["threads"] });
      setOptimistic(null);
    },
    onError: (error, content) => {
      setOptimistic(null);
      setDraft(content);
      toast.error(problemMessage(error));
    },
  });
  const decide = useMutation({
    mutationFn: (input: { approvalId: string; decision: "approve" | "reject" }) =>
      decideApproval({
        path: { approval_id: input.approvalId },
        body: { decision: input.decision },
        throwOnError: true,
      }),
    onError: (error) => toast.error(problemMessage(error)),
  });
  const cancel = useMutation({
    mutationFn: (runId: string) => cancelRun({ path: { run_id: runId }, throwOnError: true }),
    onError: (error) => toast.error(problemMessage(error)),
  });

  const running =
    live !== null && (live.status === "running" || live.status === "awaiting_approval");
  const history = messages.data ?? [];
  // While a run is live its messages are rendered by LiveRunView, not History.
  const settled =
    live && running ? history.filter((m) => m.run_id !== live.runId || m.role === "user") : history;
  const lastUser = [...history].reverse().find((m) => m.role === "user");

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [history.length, live?.text, live?.toolCalls.length, optimistic]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const content = draft.trim();
    if (!content || running || send.isPending) return;
    setDraft("");
    send.mutate(content);
  }

  return (
    <section aria-label="Conversation" className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div
        role="log"
        aria-label="Messages"
        tabIndex={0}
        className="min-h-0 flex-1 space-y-3 overflow-auto p-4"
      >
        {messages.isPending && <Spinner label="Loading conversation" />}
        {messages.isError && <ErrorNote>{problemMessage(messages.error)}</ErrorNote>}
        {messages.data?.length === 0 && !optimistic && (
          <Empty>Ask a question about your documents to get started.</Empty>
        )}
        <History messages={settled} />
        {optimistic && (
          <Bubble role="user">
            <p className="whitespace-pre-wrap">{optimistic}</p>
          </Bubble>
        )}
        {live && (running || live.status === "failed" || live.status === "cancelled") && (
          <LiveRunView
            run={live}
            busy={decide.isPending}
            onDecide={(approvalId, decision) => decide.mutate({ approvalId, decision })}
          />
        )}
        {live && !running && live.status !== "completed" && lastUser && (
          <Button variant="secondary" size="sm" onClick={() => send.mutate(lastUser.content)}>
            Retry
          </Button>
        )}
        <div ref={bottom} />
      </div>
      <form onSubmit={submit} className="border-border bg-surface flex gap-2 border-t p-3">
        <label htmlFor="message" className="sr-only">
          Message
        </label>
        <Textarea
          id="message"
          rows={2}
          value={draft}
          placeholder="Ask the Research Assistant…"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) submit(event);
          }}
        />
        {running && live ? (
          <Button variant="danger" onClick={() => cancel.mutate(live.runId)}>
            Stop
          </Button>
        ) : (
          <Button type="submit" disabled={!draft.trim() || send.isPending}>
            Send
          </Button>
        )}
      </form>
    </section>
  );
}

export function ChatPage() {
  const params: { threadId?: string } = useParams({ strict: false });
  const threadId = params.threadId;
  return (
    <div className="flex h-full flex-col md:flex-row">
      <ThreadList activeId={threadId} />
      {threadId ? (
        <Conversation key={threadId} threadId={threadId} />
      ) : (
        <div className="flex flex-1 items-center justify-center">
          <Empty>Select a conversation or start a new one.</Empty>
        </div>
      )}
    </div>
  );
}
