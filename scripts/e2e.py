"""`just test-e2e`: run Playwright against the full container stack.

Brings the compose "full" profile up (FakeProvider, demo data), runs the
browser tests against the web container, then tears the stack down. Pass
--keep to leave it running for debugging.
"""

from __future__ import annotations

import os
import sys

from _common import env_with_dotenv, run

COMPOSE = ["docker", "compose", "--profile", "full"]


def main() -> None:
    keep = "--keep" in sys.argv
    env = env_with_dotenv()
    # The e2e stack always uses the deterministic fake model.
    for key in (
        "LLM_MODEL_DEFAULT",
        "LLM_MODEL_FAST",
        "LLM_MODEL_REASONING",
        "LLM_MODEL_EMBEDDING",
    ):
        env[key] = ""
    port = env.get("COMPOSE_WEB_PORT", "3000")
    env["E2E_BASE_URL"] = os.environ.get("E2E_BASE_URL", f"http://127.0.0.1:{port}")

    run([*COMPOSE, "up", "-d", "--build", "--wait"], env=env)
    code = 1
    try:
        run(
            ["pnpm", "--filter", "@agentic/web", "exec", "playwright", "install", "chromium"],
            env=env,
        )
        code = run(["pnpm", "--filter", "@agentic/web", "run", "test:e2e"], env=env, check=False)
        if code != 0:
            run([*COMPOSE, "logs", "--tail", "80", "api", "worker"], env=env, check=False)
    finally:
        if not keep:
            run([*COMPOSE, "down", "--volumes"], env=env, check=False)
    sys.exit(code)


if __name__ == "__main__":
    main()
