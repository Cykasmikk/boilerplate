// Sign out must reach the mounted session observer, or the shell stays signed in.
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { clearSession, meKey } from "./session";

describe("clearSession", () => {
  it("signs the mounted observer out and drops other cached data", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(meKey, { display_name: "Ada" });
    queryClient.setQueryData(["threads"], [{ id: "t1" }]);
    const observer = new QueryObserver(queryClient, { queryKey: meKey, enabled: false });
    const unsubscribe = observer.subscribe(() => {});

    clearSession(queryClient);

    expect(observer.getCurrentResult().data).toBeNull();
    expect(queryClient.getQueryData(["threads"])).toBeUndefined();
    unsubscribe();
  });
});
