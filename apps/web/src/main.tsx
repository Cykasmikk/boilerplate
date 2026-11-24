import "./index.css";

import { Toaster } from "@agentic/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { ErrorBoundary } from "./components/shell";
import { applyTheme, initialTheme } from "./lib/session";
import { router } from "./router";

applyTheme(initialTheme());

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 10_000, retry: 1, refetchOnWindowFocus: false } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
        <Toaster position="bottom-right" offset={96} mobileOffset={96} closeButton />
      </QueryClientProvider>
    </ErrorBoundary>
  </StrictMode>,
);
