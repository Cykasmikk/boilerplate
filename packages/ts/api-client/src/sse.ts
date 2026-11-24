// Typed Server Sent Events for run progress, on top of fetch so that cookies
// are sent and `Last-Event-ID` can be set explicitly when reconnecting.
import type { RunEvent } from "./generated/types.gen";

export interface SseMessage {
  id?: string;
  event?: string;
  data: string;
}

export const TERMINAL_EVENTS: ReadonlySet<RunEvent["type"]> = new Set([
  "run.completed",
  "run.failed",
  "run.cancelled",
]);

/** Parse complete SSE frames out of `buffer`; returns the messages and the unparsed rest. */
export function parseSse(buffer: string): { messages: SseMessage[]; rest: string } {
  const frames = buffer.split(/\r?\n\r?\n/);
  const rest = frames.pop() ?? "";
  const messages: SseMessage[] = [];
  for (const frame of frames) {
    const message: SseMessage = { data: "" };
    const data: string[] = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (field === "id") message.id = value;
      else if (field === "event") message.event = value;
      else if (field === "data") data.push(value);
    }
    if (data.length > 0) {
      message.data = data.join("\n");
      messages.push(message);
    }
  }
  return { messages, rest };
}

export interface RunEventHandlers {
  onEvent: (event: RunEvent) => void;
  /** Called when the connection drops and a reconnect is scheduled. */
  onReconnect?: (attempt: number) => void;
  onError?: (error: unknown) => void;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}

const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Follow a run until it reaches a terminal event. Reconnects with exponential
 * backoff and resumes after the last event received, so no event is missed or
 * delivered twice.
 */
export async function subscribeRunEvents(runId: string, handlers: RunEventHandlers): Promise<void> {
  const fetchImpl = handlers.fetchImpl ?? fetch;
  let lastEventId: string | undefined;
  let attempt = 0;
  while (!handlers.signal?.aborted) {
    try {
      const response = await fetchImpl(`/api/v1/runs/${runId}/events`, {
        credentials: "include",
        headers: {
          Accept: "text/event-stream",
          ...(lastEventId ? { "Last-Event-ID": lastEventId } : {}),
        },
        signal: handlers.signal,
      });
      if (response.status >= 400 && response.status < 500) {
        handlers.onError?.(await response.json().catch(() => new Error("stream rejected")));
        return;
      }
      if (!response.ok || !response.body) throw new Error(`stream failed: ${response.status}`);
      attempt = 0;
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const parsed = parseSse(buffer + value);
        buffer = parsed.rest;
        for (const message of parsed.messages) {
          if (message.id) lastEventId = message.id;
          const event = JSON.parse(message.data) as RunEvent;
          handlers.onEvent(event);
          if (TERMINAL_EVENTS.has(event.type)) return;
        }
      }
    } catch (error) {
      if (handlers.signal?.aborted) return;
      handlers.onError?.(error);
    }
    attempt += 1;
    handlers.onReconnect?.(attempt);
    await delay(Math.min(500 * 2 ** attempt, 10_000));
  }
}
