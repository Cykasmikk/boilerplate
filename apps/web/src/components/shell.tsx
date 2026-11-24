// Application frame: navigation, theme switch, error boundary, auth gate.
import { logout } from "@agentic/api-client";
import { Button, Spinner } from "@agentic/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, Outlet } from "@tanstack/react-router";
import { Component, useState, type ErrorInfo, type ReactNode } from "react";

import { applyTheme, can, initialTheme, meKey, useMe } from "../lib/session";

const NAV = [
  { to: "/", label: "Chat", permission: "threads:read" },
  { to: "/documents", label: "Documents", permission: "documents:read" },
  { to: "/approvals", label: "Approvals", permission: "approvals:read" },
  { to: "/usage", label: "Usage", permission: "usage:read" },
  { to: "/admin", label: "Admin", permission: "admin:users" },
] as const;

export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  override state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  override componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("ui_error", error, info.componentStack);
  }

  override render() {
    if (!this.state.error) return this.props.children;
    return (
      <div role="alert" className="border-danger m-6 rounded-lg border p-6">
        <h2 className="text-lg font-semibold">Something went wrong</h2>
        <p className="text-muted-foreground mt-1 text-sm">
          The page could not be displayed. Your data is safe.
        </p>
        <Button className="mt-4" onClick={() => this.setState({ error: null })}>
          Try again
        </Button>
      </div>
    );
  }
}

export function AppShell() {
  const me = useMe();
  const queryClient = useQueryClient();
  const [dark, setDark] = useState(initialTheme);

  if (me.isPending) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner label="Loading your workspace" />
      </div>
    );
  }
  if (!me.data) return <Navigate to="/login" />;
  const user = me.data;

  async function signOut() {
    await logout();
    queryClient.clear();
    queryClient.setQueryData(meKey, null);
  }

  return (
    <div className="flex h-full flex-col">
      <a
        href="#main"
        className="focus:bg-surface sr-only focus:not-sr-only focus:absolute focus:z-50 focus:p-2"
      >
        Skip to content
      </a>
      <header className="border-border bg-surface flex flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-2">
        <span className="font-semibold">Agentic</span>
        <nav aria-label="Main" className="flex flex-1 flex-wrap gap-1">
          {NAV.filter((item) => can(user, item.permission)).map((item) => (
            <Link
              key={item.to}
              to={item.to}
              className="hover:bg-muted rounded-md px-3 py-1.5 text-sm"
              activeProps={{ className: "bg-muted font-medium", "aria-current": "page" }}
              activeOptions={{ exact: item.to === "/" }}
            >
              {item.label}
            </Link>
          ))}
        </nav>
        <span className="text-muted-foreground hidden text-sm sm:inline">
          {user.display_name} · {user.tenant.name}
        </span>
        <Button
          variant="ghost"
          size="sm"
          aria-pressed={dark}
          onClick={() => {
            applyTheme(!dark);
            setDark(!dark);
          }}
        >
          {dark ? "Light mode" : "Dark mode"}
        </Button>
        <Button variant="secondary" size="sm" onClick={() => void signOut()}>
          Sign out
        </Button>
      </header>
      <main id="main" tabIndex={0} className="min-h-0 flex-1 overflow-auto">
        <ErrorBoundary>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  );
}

export function Page({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mx-auto max-w-5xl p-4 sm:p-6">
      <h1 className="mb-4 text-xl font-semibold">{title}</h1>
      {children}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-muted-foreground py-8 text-center text-sm">{children}</p>;
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return (
    <p role="alert" className="border-danger text-danger rounded-md border p-3 text-sm">
      {children}
    </p>
  );
}
