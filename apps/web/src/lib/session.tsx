// Session and API helpers shared by every feature.
import { getMe, setCsrfToken, type Me } from "@agentic/api-client";
import { useQuery, type QueryClient } from "@tanstack/react-query";

export const meKey = ["me"] as const;

/** The signed in principal, or null when not signed in. */
export function useMe() {
  return useQuery({
    queryKey: meKey,
    queryFn: async (): Promise<Me | null> => {
      const { data, response } = await getMe();
      if (response?.status === 401 || !data) return null;
      setCsrfToken(data.csrf_token);
      return data;
    },
    staleTime: 60_000,
    retry: false,
  });
}

/**
 * Forget the signed in user and every cached response after logout.
 *
 * `meKey` is set to null in place rather than cleared: `queryClient.clear()`
 * would detach the mounted `useMe` observer from the cache, so the app shell
 * kept showing the signed in UI until the next reload.
 */
export function clearSession(queryClient: QueryClient): void {
  queryClient.setQueryData(meKey, null);
  queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== meKey[0] });
}

export function can(me: Me | null | undefined, permission: string): boolean {
  return me?.permissions.includes(permission) ?? false;
}

/** Unwrap a generated SDK call made with `throwOnError: true`. */
export async function unwrap<T>(call: Promise<{ data: T }>): Promise<T> {
  return (await call).data;
}

export function formatDate(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString() : "";
}

export function formatCost(value = 0): string {
  return `$${value.toFixed(value < 0.01 ? 5 : 2)}`;
}

export function applyTheme(dark: boolean): void {
  document.documentElement.classList.toggle("dark", dark);
  localStorage.setItem("theme", dark ? "dark" : "light");
}

export function initialTheme(): boolean {
  const stored = localStorage.getItem("theme");
  return stored ? stored === "dark" : window.matchMedia("(prefers-color-scheme: dark)").matches;
}
