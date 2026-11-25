"""Security gate for SARIF reports (CodeQL, Trivy).

Usage: python scripts/sarif_gate.py <report.sarif | dir> [--min-severity 7.0]

Writes every finding to the job summary and exits 1 if any finding scores at
or above the minimum CVSS-style ``security-severity`` (7.0 = high). This keeps
the gate identical whether or not GitHub code scanning is enabled for the
repository: code scanning is for triage, this script is what blocks a merge.

Standard library only, so it runs on a bare CI runner before ``uv sync``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HIGH = 7.0


@dataclass(frozen=True)
class Finding:
    tool: str
    rule: str
    severity: float
    location: str
    message: str


def _severity(rule: dict[str, Any] | None, result: dict[str, Any]) -> float:
    for props in (result.get("properties"), (rule or {}).get("properties")):
        if props and "security-severity" in props:
            return float(props["security-severity"])
    # Non-security results (quality queries) carry only a SARIF level.
    return {"error": HIGH, "warning": 4.0}.get(result.get("level", "warning"), 0.0)


def _rules(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    tool = run.get("tool", {})
    components = [tool.get("driver", {}), *tool.get("extensions", [])]
    return {r["id"]: r for c in components for r in c.get("rules", []) if "id" in r}


def _location(result: dict[str, Any]) -> str:
    for loc in result.get("locations", []):
        physical = loc.get("physicalLocation", {})
        uri = physical.get("artifactLocation", {}).get("uri", "")
        line = physical.get("region", {}).get("startLine")
        if uri:
            return f"{uri}:{line}" if line else uri
    return "-"


def findings(report: Path) -> list[Finding]:
    sarif = json.loads(report.read_text(encoding="utf-8"))
    found: list[Finding] = []
    for run in sarif.get("runs", []):
        name = run.get("tool", {}).get("driver", {}).get("name", report.stem)
        rules = _rules(run)
        for result in run.get("results", []):
            if result.get("suppressions"):
                continue
            rule_id = result.get("ruleId", "?")
            message = result.get("message", {}).get("text", "").splitlines()
            found.append(
                Finding(
                    tool=name,
                    rule=rule_id,
                    severity=_severity(rules.get(rule_id), result),
                    location=_location(result),
                    message=message[0] if message else "",
                )
            )
    return sorted(found, key=lambda f: -f.severity)


def summary(items: list[Finding], threshold: float) -> str:
    blocking = sum(f.severity >= threshold for f in items)
    lines = [f"### Security gate: {blocking} blocking, {len(items)} total\n"]
    if items:
        lines += [
            "| Severity | Tool | Rule | Location | Message |",
            "| --- | --- | --- | --- | --- |",
        ]
        for f in items:
            mark = " (blocking)" if f.severity >= threshold else ""
            message = f.message.replace("|", "\\|")[:200]
            lines.append(
                f"| {f.severity:.1f}{mark} | {f.tool} | `{f.rule}` | `{f.location}` | {message} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, help="a .sarif file or a directory of them")
    parser.add_argument("--min-severity", type=float, default=HIGH)
    args = parser.parse_args()

    reports = sorted(args.path.glob("*.sarif")) if args.path.is_dir() else [args.path]
    if not reports:
        print(f"no SARIF reports found at {args.path}", file=sys.stderr)
        sys.exit(1)  # a missing report means the scanner did not run: never pass silently

    items = [f for report in reports for f in findings(report)]
    text = summary(items, args.min_severity)
    print(text)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(step_summary).open("a", encoding="utf-8") as fh:
            fh.write(text)
    sys.exit(1 if any(f.severity >= args.min_severity for f in items) else 0)


if __name__ == "__main__":
    main()
