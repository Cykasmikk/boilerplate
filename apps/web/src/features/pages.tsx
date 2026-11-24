// Login, run trace, documents, approvals inbox, usage and admin screens.
// Each is a thin view over the generated API client and TanStack Query.
import {
  createApiKey,
  decideApproval,
  deleteDocument,
  getAuthConfig,
  getRunTrace,
  getUsage,
  listApiKeys,
  listApprovals,
  listAuditLog,
  listDocuments,
  listRoles,
  listUsers,
  login,
  problemMessage,
  revokeApiKey,
  setCsrfToken,
  updateUser,
  uploadDocument,
  type UsageBucket,
} from "@agentic/api-client";
import { Badge, Button, Card, Input, Label, Spinner, toast, type BadgeTone } from "@agentic/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate, useParams } from "@tanstack/react-router";
import { useState, type FormEvent, type ReactNode } from "react";

import { Empty, ErrorNote, Page } from "../components/shell";
import { can, formatCost, formatDate, meKey, unwrap, useMe } from "../lib/session";

const STATUS_TONES: Record<string, BadgeTone> = {
  ready: "success",
  completed: "success",
  approved: "success",
  pending: "warning",
  processing: "info",
  running: "info",
  queued: "info",
  awaiting_approval: "warning",
  failed: "danger",
  rejected: "danger",
  cancelled: "neutral",
};

function Status({ value }: { value: string }) {
  return <Badge tone={STATUS_TONES[value] ?? "neutral"}>{value.replace("_", " ")}</Badge>;
}

function Table({
  caption,
  head,
  children,
}: {
  caption: string;
  head: string[];
  children: ReactNode;
}) {
  return (
    <div
      role="region"
      aria-label={caption}
      tabIndex={0}
      className="border-border bg-surface overflow-x-auto rounded-lg border"
    >
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="border-border bg-muted border-b">
          <tr>
            {head.map((label) => (
              <th key={label} scope="col" className="px-3 py-2 font-medium">
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&>tr]:border-border [&_td]:px-3 [&_td]:py-2 [&>tr]:border-b [&>tr:last-child]:border-0">
          {children}
        </tbody>
      </table>
    </div>
  );
}

function QueryState({
  query,
}: {
  query: { isPending: boolean; isError: boolean; error: unknown };
}) {
  if (query.isPending) return <Spinner />;
  if (query.isError) return <ErrorNote>{problemMessage(query.error)}</ErrorNote>;
  return null;
}

// --------------------------------------------------------------------------- login
export function LoginPage() {
  const me = useMe();
  const queryClient = useQueryClient();
  const config = useQuery({
    queryKey: ["auth-config"],
    queryFn: () => unwrap(getAuthConfig({ throwOnError: true })),
  });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const signIn = useMutation({
    mutationFn: () => unwrap(login({ body: { email, password }, throwOnError: true })),
    onSuccess: (data) => {
      setCsrfToken(data.csrf_token);
      queryClient.setQueryData(meKey, data);
    },
  });

  if (me.data) return <Navigate to="/" />;

  function submit(event: FormEvent) {
    event.preventDefault();
    signIn.mutate();
  }

  return (
    <main className="flex h-full items-center justify-center p-4">
      <Card className="w-full max-w-sm p-6">
        <h1 className="mb-4 text-xl font-semibold">Sign in to Agentic</h1>
        <QueryState query={config} />
        {config.data?.mode === "oidc" && (
          <a
            href={config.data.oidc_login_url ?? "#"}
            className="bg-primary text-primary-foreground inline-flex h-10 w-full items-center justify-center rounded-md text-sm font-medium"
          >
            Continue with single sign on
          </a>
        )}
        {config.data?.mode === "dev" && (
          <form onSubmit={submit} className="space-y-3">
            <div>
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                autoComplete="username"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </div>
            <div>
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </div>
            {signIn.isError && <ErrorNote>{problemMessage(signIn.error)}</ErrorNote>}
            <Button type="submit" className="w-full" disabled={signIn.isPending}>
              Sign in
            </Button>
            <p className="text-muted-foreground text-xs">
              Development sign in. Demo account: admin@example.com / demo-admin-password
            </p>
          </form>
        )}
      </Card>
    </main>
  );
}

// --------------------------------------------------------------------------- trace
export function TracePage() {
  const params: { runId?: string } = useParams({ strict: false });
  const runId = params.runId;
  const trace = useQuery({
    queryKey: ["trace", runId],
    queryFn: () => unwrap(getRunTrace({ path: { run_id: runId ?? "" }, throwOnError: true })),
    enabled: Boolean(runId),
  });
  const data = trace.data;
  return (
    <Page title="Run trace">
      <QueryState query={trace} />
      {data && (
        <div className="space-y-4">
          <Card className="flex flex-wrap gap-x-6 gap-y-1 p-4 text-sm">
            <span>
              Status <Status value={data.run.status} />
            </span>
            <span>Steps {data.run.step_count}</span>
            <span>Input tokens {data.run.usage.input_tokens}</span>
            <span>Output tokens {data.run.usage.output_tokens}</span>
            <span>Cost {formatCost(data.run.usage.cost_usd)}</span>
            <span>
              Prompt {data.run.prompt_name} v{data.run.prompt_version}
            </span>
            {data.run.error_message && (
              <span className="text-danger">{data.run.error_message}</span>
            )}
          </Card>
          <Table
            caption="Steps"
            head={["#", "Kind", "Model", "Tokens in / out", "Latency", "Cost"]}
          >
            {data.steps.map((step) => (
              <tr key={step.id}>
                <td>{step.index}</td>
                <td>{step.kind}</td>
                <td>{step.model ?? "—"}</td>
                <td>
                  {step.input_tokens} / {step.output_tokens}
                </td>
                <td>{step.latency_ms} ms</td>
                <td>{formatCost(step.cost_usd)}</td>
              </tr>
            ))}
          </Table>
          <h2 className="font-medium">Tool calls</h2>
          {data.tool_calls.length === 0 && <Empty>This run called no tools.</Empty>}
          {data.tool_calls.map((call) => (
            <Card key={call.id} className="p-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono font-medium">{call.name}</span>
                <Status value={call.status} />
                <span className="text-muted-foreground">{call.latency_ms ?? 0} ms</span>
              </div>
              <pre tabIndex={0} className="bg-muted mt-2 overflow-x-auto rounded p-2 text-xs">
                {JSON.stringify(call.arguments, null, 2)}
              </pre>
              {call.result && (
                <pre
                  tabIndex={0}
                  className="bg-muted mt-2 max-h-60 overflow-auto rounded p-2 text-xs whitespace-pre-wrap"
                >
                  {call.result}
                </pre>
              )}
            </Card>
          ))}
        </div>
      )}
    </Page>
  );
}

// --------------------------------------------------------------------------- documents
export function DocumentsPage() {
  const me = useMe();
  const queryClient = useQueryClient();
  const documents = useQuery({
    queryKey: ["documents"],
    queryFn: () => unwrap(listDocuments({ query: { limit: 100 }, throwOnError: true })),
    // Poll while anything is still being ingested.
    refetchInterval: (query) =>
      query.state.data?.items.some((d) => d.status === "pending" || d.status === "processing")
        ? 1500
        : false,
  });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["documents"] });
  const upload = useMutation({
    mutationFn: (file: File) => uploadDocument({ body: { file }, throwOnError: true }),
    onSuccess: async () => {
      toast.success("Upload received. Ingestion has started.");
      await refresh();
    },
    onError: (error) => toast.error(problemMessage(error)),
  });
  const remove = useMutation({
    mutationFn: (id: string) => deleteDocument({ path: { document_id: id }, throwOnError: true }),
    onSuccess: refresh,
    onError: (error) => toast.error(problemMessage(error)),
  });
  const canWrite = can(me.data, "documents:write");

  return (
    <Page title="Documents">
      {canWrite && (
        <Card className="mb-4 p-4">
          <Label htmlFor="file">Upload a document (PDF, DOCX, Markdown, HTML or text)</Label>
          <Input
            id="file"
            type="file"
            className="py-2"
            accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt"
            disabled={upload.isPending}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) upload.mutate(file);
              event.target.value = "";
            }}
          />
        </Card>
      )}
      <QueryState query={documents} />
      {documents.data?.items.length === 0 && <Empty>No documents yet.</Empty>}
      {documents.data && documents.data.items.length > 0 && (
        <Table caption="Documents" head={["Name", "Status", "Chunks", "Uploaded", ""]}>
          {documents.data.items.map((document) => (
            <tr key={document.id}>
              <td>
                {document.title}
                {document.error && <div className="text-danger text-xs">{document.error}</div>}
              </td>
              <td>
                <Status value={document.status} />
              </td>
              <td>{document.chunk_count}</td>
              <td>{formatDate(document.created_at)}</td>
              <td className="text-right">
                {canWrite && (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Delete ${document.title}`}
                    onClick={() => remove.mutate(document.id)}
                  >
                    Delete
                  </Button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Page>
  );
}

// --------------------------------------------------------------------------- approvals
export function ApprovalsPage() {
  const me = useMe();
  const queryClient = useQueryClient();
  const approvals = useQuery({
    queryKey: ["approvals"],
    queryFn: () => unwrap(listApprovals({ query: { limit: 50 }, throwOnError: true })),
    refetchInterval: 5000,
  });
  const decide = useMutation({
    mutationFn: (input: { id: string; decision: "approve" | "reject" }) =>
      decideApproval({
        path: { approval_id: input.id },
        body: { decision: input.decision },
        throwOnError: true,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["approvals"] }),
    onError: (error) => toast.error(problemMessage(error)),
  });
  const canDecide = can(me.data, "approvals:decide");

  return (
    <Page title="Approvals">
      <QueryState query={approvals} />
      {approvals.data?.items.length === 0 && <Empty>Nothing is waiting for approval.</Empty>}
      <div className="space-y-3">
        {approvals.data?.items.map((approval) => (
          <Card key={approval.id} className="p-4 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-medium">{approval.tool_name}</span>
              <Status value={approval.status} />
              <span className="text-muted-foreground">{formatDate(approval.requested_at)}</span>
            </div>
            <pre tabIndex={0} className="bg-muted mt-2 overflow-x-auto rounded p-2 text-xs">
              {JSON.stringify(approval.arguments, null, 2)}
            </pre>
            {approval.status === "pending" && canDecide && (
              <div className="mt-3 flex gap-2">
                <Button
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() => decide.mutate({ id: approval.id, decision: "approve" })}
                >
                  Approve
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={decide.isPending}
                  onClick={() => decide.mutate({ id: approval.id, decision: "reject" })}
                >
                  Reject
                </Button>
              </div>
            )}
          </Card>
        ))}
      </div>
    </Page>
  );
}

// --------------------------------------------------------------------------- usage
function UsageTable({ caption, rows }: { caption: string; rows: UsageBucket[] }) {
  return (
    <section>
      <h2 className="mb-2 font-medium">{caption}</h2>
      <Table caption={caption} head={["", "Requests", "Input tokens", "Output tokens", "Cost"]}>
        {rows.map((row) => (
          <tr key={row.key}>
            <td>{row.label}</td>
            <td>{row.requests}</td>
            <td>{row.input_tokens}</td>
            <td>{row.output_tokens}</td>
            <td>{formatCost(row.cost_usd)}</td>
          </tr>
        ))}
      </Table>
    </section>
  );
}

export function UsagePage() {
  const usage = useQuery({
    queryKey: ["usage"],
    queryFn: () => unwrap(getUsage({ throwOnError: true })),
  });
  return (
    <Page title="Usage (last 30 days)">
      <QueryState query={usage} />
      {usage.data && (
        <div className="space-y-6">
          <UsageTable caption="Total" rows={[usage.data.totals]} />
          <UsageTable caption="By model" rows={usage.data.by_model} />
          <UsageTable caption="By user" rows={usage.data.by_user} />
          <UsageTable caption="By day" rows={usage.data.by_day} />
        </div>
      )}
    </Page>
  );
}

// --------------------------------------------------------------------------- admin
export function AdminPage() {
  const me = useMe();
  const queryClient = useQueryClient();
  const [newKey, setNewKey] = useState<string | null>(null);
  const [keyName, setKeyName] = useState("");
  const users = useQuery({
    queryKey: ["admin-users"],
    queryFn: () => unwrap(listUsers({ query: { limit: 100 }, throwOnError: true })),
  });
  const roles = useQuery({
    queryKey: ["admin-roles"],
    queryFn: () => unwrap(listRoles({ throwOnError: true })),
    enabled: can(me.data, "admin:roles"),
  });
  const keys = useQuery({
    queryKey: ["admin-keys"],
    queryFn: () => unwrap(listApiKeys({ query: { limit: 100 }, throwOnError: true })),
    enabled: can(me.data, "admin:api_keys"),
  });
  const audit = useQuery({
    queryKey: ["admin-audit"],
    queryFn: () => unwrap(listAuditLog({ query: { limit: 20 }, throwOnError: true })),
    enabled: can(me.data, "admin:audit"),
  });
  const onError = (error: unknown) => toast.error(problemMessage(error));
  const setRole = useMutation({
    mutationFn: (input: { id: string; role: string }) =>
      updateUser({
        path: { user_id: input.id },
        body: { roles: [input.role] },
        throwOnError: true,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["admin-users"] }),
    onError,
  });
  const setActive = useMutation({
    mutationFn: (input: { id: string; active: boolean }) =>
      updateUser({
        path: { user_id: input.id },
        body: { is_active: input.active },
        throwOnError: true,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["admin-users"] }),
    onError,
  });
  const addKey = useMutation({
    mutationFn: () =>
      unwrap(createApiKey({ body: { name: keyName, role: "member" }, throwOnError: true })),
    onSuccess: async (created) => {
      setNewKey(created.key);
      setKeyName("");
      await queryClient.invalidateQueries({ queryKey: ["admin-keys"] });
    },
    onError,
  });
  const revoke = useMutation({
    mutationFn: (id: string) => revokeApiKey({ path: { key_id: id }, throwOnError: true }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["admin-keys"] }),
    onError,
  });

  return (
    <Page title="Administration">
      <div className="space-y-8">
        <section>
          <h2 className="mb-2 font-medium">Users</h2>
          <QueryState query={users} />
          {users.data && (
            <Table caption="Users" head={["Email", "Role", "Status", ""]}>
              {users.data.items.map((user) => (
                <tr key={user.id}>
                  <td>{user.email}</td>
                  <td>
                    <label className="sr-only" htmlFor={`role-${user.id}`}>
                      Role for {user.email}
                    </label>
                    <select
                      id={`role-${user.id}`}
                      className="border-border bg-background h-8 rounded-md border px-2"
                      value={user.roles[0] ?? ""}
                      onChange={(event) =>
                        setRole.mutate({ id: user.id, role: event.target.value })
                      }
                    >
                      {(roles.data ?? []).map((role) => (
                        <option key={role.id} value={role.name}>
                          {role.name}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <Status value={user.is_active ? "ready" : "cancelled"} />
                  </td>
                  <td className="text-right">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setActive.mutate({ id: user.id, active: !user.is_active })}
                    >
                      {user.is_active ? "Deactivate" : "Activate"}
                    </Button>
                  </td>
                </tr>
              ))}
            </Table>
          )}
        </section>

        {can(me.data, "admin:api_keys") && (
          <section>
            <h2 className="mb-2 font-medium">API keys</h2>
            <form
              className="mb-3 flex gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                addKey.mutate();
              }}
            >
              <label htmlFor="key-name" className="sr-only">
                Key name
              </label>
              <Input
                id="key-name"
                placeholder="Key name"
                required
                value={keyName}
                onChange={(event) => setKeyName(event.target.value)}
              />
              <Button type="submit" disabled={addKey.isPending}>
                Create key
              </Button>
            </form>
            {newKey && (
              <p
                role="status"
                className="border-border bg-muted mb-3 rounded-md border p-3 text-sm"
              >
                Copy this key now. It will not be shown again:
                <code className="mt-1 block font-mono break-all">{newKey}</code>
              </p>
            )}
            {keys.data && (
              <Table caption="API keys" head={["Name", "Prefix", "Role", "Expires", ""]}>
                {keys.data.items.map((key) => (
                  <tr key={key.id}>
                    <td>{key.name}</td>
                    <td className="font-mono">{key.prefix}</td>
                    <td>{key.role}</td>
                    <td>{key.revoked_at ? "revoked" : formatDate(key.expires_at)}</td>
                    <td className="text-right">
                      {!key.revoked_at && (
                        <Button variant="ghost" size="sm" onClick={() => revoke.mutate(key.id)}>
                          Revoke
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </Table>
            )}
          </section>
        )}

        {roles.data && (
          <section>
            <h2 className="mb-2 font-medium">Roles</h2>
            <Table caption="Roles" head={["Role", "Permissions"]}>
              {roles.data.map((role) => (
                <tr key={role.id}>
                  <td>{role.name}</td>
                  <td className="text-muted-foreground">{role.permissions.join(", ")}</td>
                </tr>
              ))}
            </Table>
          </section>
        )}

        {audit.data && (
          <section>
            <h2 className="mb-2 font-medium">Recent audit log</h2>
            <Table caption="Audit log" head={["When", "Who", "Action", "Target"]}>
              {audit.data.items.map((entry) => (
                <tr key={entry.id}>
                  <td>{formatDate(entry.created_at)}</td>
                  <td>{entry.actor_label}</td>
                  <td>{entry.action}</td>
                  <td>{entry.target_type}</td>
                </tr>
              ))}
            </Table>
          </section>
        )}
      </div>
    </Page>
  );
}
