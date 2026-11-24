// Public entry point of the API client. Everything under ./generated is
// produced by `just gen-client`; only the small helpers here are hand written.
import { client } from "./generated/client.gen";

export * from "./generated/sdk.gen";
export type * from "./generated/types.gen";
export { client };
export { parseSse, subscribeRunEvents, TERMINAL_EVENTS } from "./sse";
export type { RunEventHandlers, SseMessage } from "./sse";

let csrfToken: string | null = null;

/** Remember the CSRF token returned by `/auth/me` or `/auth/login`. */
export function setCsrfToken(token: string | null | undefined): void {
  csrfToken = token ?? null;
}

/** Problem Details (RFC 9457) as returned by every failing API call. */
export interface ApiProblem {
  status: number;
  code: string;
  title: string;
  detail?: string;
  request_id?: string;
}

export function isApiProblem(value: unknown): value is ApiProblem {
  return typeof value === "object" && value !== null && "status" in value && "code" in value;
}

export function problemMessage(error: unknown): string {
  if (isApiProblem(error)) return error.detail ?? error.title;
  if (error instanceof Error) return error.message;
  return "Something went wrong";
}

// Same origin by default: the web server proxies /api to the API service, so
// the session cookie is first party and no CORS is involved.
client.setConfig({ baseUrl: "", credentials: "include" });
client.interceptors.request.use((request) => {
  if (csrfToken && !["GET", "HEAD", "OPTIONS"].includes(request.method)) {
    request.headers.set("X-CSRF-Token", csrfToken);
  }
  return request;
});
