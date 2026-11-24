// Type safe routes (TanStack Router, code based). To add a screen: write the
// component under src/features, add a route here, and a NAV entry in shell.tsx.
import { createRootRoute, createRoute, createRouter, Outlet } from "@tanstack/react-router";

import { AppShell } from "./components/shell";
import { ChatPage } from "./features/chat/chat-page";
import {
  AdminPage,
  ApprovalsPage,
  DocumentsPage,
  LoginPage,
  TracePage,
  UsagePage,
} from "./features/pages";

const rootRoute = createRootRoute({ component: Outlet });
const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  component: LoginPage,
});
const appRoute = createRoute({ getParentRoute: () => rootRoute, id: "app", component: AppShell });
const app = () => appRoute;

const routeTree = rootRoute.addChildren([
  loginRoute,
  appRoute.addChildren([
    createRoute({ getParentRoute: app, path: "/", component: ChatPage }),
    createRoute({ getParentRoute: app, path: "/threads/$threadId", component: ChatPage }),
    createRoute({ getParentRoute: app, path: "/runs/$runId", component: TracePage }),
    createRoute({ getParentRoute: app, path: "/documents", component: DocumentsPage }),
    createRoute({ getParentRoute: app, path: "/approvals", component: ApprovalsPage }),
    createRoute({ getParentRoute: app, path: "/usage", component: UsagePage }),
    createRoute({ getParentRoute: app, path: "/admin", component: AdminPage }),
  ]),
]);

export const router = createRouter({ routeTree, defaultPreload: "intent" });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
