"""`just dev`: migrate, seed, then run API, worker and web with hot reload.

Postgres and Redis are started by the justfile (docker compose) before this
script runs. One Ctrl+C stops everything.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time

from _common import ROOT, env_with_dotenv, run, which

COLORS = {"api": "\033[36m", "worker": "\033[35m", "web": "\033[32m"}
RESET = "\033[0m"


def stream(name: str, proc: subprocess.Popen[str]) -> None:
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(f"{COLORS[name]}{name:<6}{RESET} | {line}")
        sys.stdout.flush()


def main() -> None:
    env = env_with_dotenv()
    env.setdefault("PYTHONUNBUFFERED", "1")
    api_port = env.get("API_PORT", "8000")
    web_port = env.get("WEB_PORT", "5173")

    run(["uv", "run", "alembic", "-c", "packages/py/db/alembic.ini", "upgrade", "head"], env=env)
    run(["uv", "run", "python", "-m", "agentic_services.seed"], env=env)

    commands: dict[str, list[str]] = {
        "api": [
            "uv",
            "run",
            "uvicorn",
            "agentic_api.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            api_port,
            "--reload",
            "--reload-dir",
            "apps/api/src",
            "--reload-dir",
            "packages/py",
        ],
        "worker": [
            "uv",
            "run",
            "watchfiles",
            "--filter",
            "python",
            "python -m agentic_worker",
            "apps/worker/src",
            "packages/py",
        ],
        "web": ["pnpm", "--filter", "@agentic/web", "run", "dev", "--port", web_port],
    }

    procs: dict[str, subprocess.Popen[str]] = {}
    for name, cmd in commands.items():
        procs[name] = subprocess.Popen(
            [which(cmd[0]), *cmd[1:]],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        threading.Thread(target=stream, args=(name, procs[name]), daemon=True).start()

    print(f"\n  web  http://localhost:{web_port}\n  api  http://localhost:{api_port}/api/docs\n")
    print("  demo login  admin@example.com / demo-admin-password\n", flush=True)

    exit_code = 0
    try:
        while True:
            for name, proc in procs.items():
                code = proc.poll()
                if code is not None:
                    print(f"{name} exited with code {code}; stopping the others")
                    exit_code = code or 1
                    raise KeyboardInterrupt
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for proc in procs.values():
            if proc.poll() is None:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        check=False,
                    )
                else:
                    proc.terminate()
        for proc in procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
