"""`just helm-check`: lint and render the chart.

Uses the local `helm` binary when present, otherwise the official container
image, so contributors do not have to install Helm.
"""

from __future__ import annotations

import shutil

from _common import ROOT, run

CHART = "infra/helm/agentic"
IMAGE = "alpine/helm:3.19.0"
VARIANTS = [[], ["--set", "openshift.enabled=true"], ["--set", "ingress.enabled=false"]]


def helm(*args: str) -> None:
    if shutil.which("helm"):
        run(["helm", *args])
    else:
        run(["docker", "run", "--rm", "-v", f"{ROOT}:/work", "-w", "/work", IMAGE, *args])


def main() -> None:
    helm("lint", CHART, "--strict")
    for extra in VARIANTS:
        helm("template", "agentic", CHART, "--namespace", "agentic", *extra)
    print("helm chart ok")


if __name__ == "__main__":
    main()
