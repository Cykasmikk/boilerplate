"""Fail if the committed OpenAPI document or generated client is stale.

Regenerates both from the backend and compares file hashes before and after,
so it works in any checkout (it does not depend on git state).
"""

from __future__ import annotations

import hashlib
import sys

from _common import ROOT, run

CLIENT = ROOT / "packages" / "ts" / "api-client"
TRACKED = [CLIENT / "openapi.json", CLIENT / "src" / "generated"]


def snapshot() -> dict[str, str]:
    digests: dict[str, str] = {}
    for target in TRACKED:
        files = [target] if target.is_file() else sorted(target.rglob("*"))
        for path in files:
            if path.is_file():
                # Normalise line endings so Windows checkouts compare equal.
                data = path.read_bytes().replace(b"\r\n", b"\n")
                digests[str(path.relative_to(ROOT))] = hashlib.sha256(data).hexdigest()
    return digests


def main() -> None:
    before = snapshot()
    run(["uv", "run", "python", "-m", "agentic_api.openapi", str(CLIENT / "openapi.json")])
    run(["pnpm", "--filter", "@agentic/api-client", "run", "generate"])
    after = snapshot()
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    if changed:
        print("\nThe generated API client is out of date. Changed files:")
        for name in changed:
            print(f"  {name}")
        print("\nRun `just gen-client` and commit the result.")
        sys.exit(1)
    print("generated client is in sync with the backend")


if __name__ == "__main__":
    main()
