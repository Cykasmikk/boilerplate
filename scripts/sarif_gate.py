"""Security gate for SARIF reports (CodeQL, Trivy).

Usage: python scripts/sarif_gate.py <report.sarif | dir> [--min-severity 7.0]
       [--suppressions .github/security-suppressions.json]

Writes every finding to the job summary and exits 1 if any finding scores at
or above the minimum CVSS-style ``security-severity`` (7.0 = high). This keeps
the gate identical whether or not GitHub code scanning is enabled for the
repository: code scanning is for triage, this script is what blocks a merge.

Reviewed false positives live in the suppressions file. Each entry matches one
rule in one file, must give a reason, and expires, so it is reviewed again
rather than forgotten. An expired entry stops suppressing.

Standard library only, so it runs on a bare CI runner before ``uv sync``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

HIGH = 7.0


@dataclass(frozen=True)
class Finding:
    tool: str
    rule: str
    severity: float
    path: str
    location: str
    message: str
    suppressed_by: str = ""


@dataclass(frozen=True)
class Suppression:
    rule: str
    path: str
    reason: str
    expires: date

    def matches(self, finding: Finding) -> bool:
        return finding.rule == self.rule and finding.path.lstrip("/") == self.path.lstrip("/")


def load_suppressions(file: Path | None, today: date) -> list[Suppression]:
    if file is None or not file.exists():
        return []
    active: list[Suppression] = []
    for entry in json.loads(file.read_text(encoding="utf-8"))["suppressions"]:
        if not entry.get("reason", "").strip():
            sys.exit(f"{file}: suppression for {entry.get('rule')} has no reason")
        item = Suppression(
            rule=entry["rule"],
            path=entry["path"],
            reason=entry["reason"],
            expires=date.fromisoformat(entry["expires"]),
        )
        if item.expires < today:
            print(f"warning: expired suppression ignored: {item.rule} in {item.path}")
            continue
        active.append(item)
    return active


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


def _location(result: dict[str, Any]) -> tuple[str, str]:
    """Return ``(path, path:line)`` of the primary location."""
    for loc in result.get("locations", []):
        physical = loc.get("physicalLocation", {})
        uri = physical.get("artifactLocation", {}).get("uri", "")
        line = physical.get("region", {}).get("startLine")
        if uri:
            return uri, f"{uri}:{line}" if line else uri
    return "", "-"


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
            path, location = _location(result)
            found.append(
                Finding(
                    tool=name,
                    rule=rule_id,
                    severity=_severity(rules.get(rule_id), result),
                    path=path,
                    location=location,
                    message=message[0] if message else "",
                )
            )
    return sorted(found, key=lambda f: -f.severity)


def blocks(finding: Finding, threshold: float) -> bool:
    return finding.severity >= threshold and not finding.suppressed_by


def summary(items: list[Finding], threshold: float) -> str:
    blocking = sum(blocks(f, threshold) for f in items)
    suppressed = sum(bool(f.suppressed_by) for f in items)
    lines = [
        f"### Security gate: {blocking} blocking, {suppressed} suppressed, {len(items)} total\n"
    ]
    if items:
        lines += [
            "| Severity | Tool | Rule | Location | Message |",
            "| --- | --- | --- | --- | --- |",
        ]
        for f in items:
            if f.suppressed_by:
                mark = f" (suppressed: {f.suppressed_by})"
            else:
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
    parser.add_argument(
        "--suppressions", type=Path, default=Path(".github/security-suppressions.json")
    )
    args = parser.parse_args()

    reports = sorted(args.path.glob("*.sarif")) if args.path.is_dir() else [args.path]
    if not reports:
        print(f"no SARIF reports found at {args.path}", file=sys.stderr)
        sys.exit(1)  # a missing report means the scanner did not run: never pass silently

    suppressions = load_suppressions(args.suppressions, datetime.now(tz=UTC).date())
    items = [_suppress(f, suppressions) for report in reports for f in findings(report)]
    text = summary(items, args.min_severity)
    print(text)
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(step_summary).open("a", encoding="utf-8") as fh:
            fh.write(text)
    sys.exit(1 if any(blocks(f, args.min_severity) for f in items) else 0)


def _suppress(finding: Finding, suppressions: list[Suppression]) -> Finding:
    for item in suppressions:
        if item.matches(finding):
            return Finding(**{**finding.__dict__, "suppressed_by": item.reason[:80]})
    return finding


if __name__ == "__main__":
    main()
