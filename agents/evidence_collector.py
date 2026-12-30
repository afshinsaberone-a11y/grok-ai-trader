"""Collect selected GitHub Actions evidence artifacts into the current workspace.

The collector downloads only named, pre-approved artifacts from known ForexAI runs.
It never downloads market data or OOS data and never fabricates evidence.

Historical artifacts may expire. Missing artifacts are recorded as unavailable and
remain missing; the collector continues so the deterministic mission can issue HOLD
instead of aborting before it writes its report.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

SOURCES = (
    (34019276235, "robustness-validation-v29-1-M5", "reports/evidence/v29.1/M5"),
    (34020209424, "robustness-validation-v29-1-M1", "reports/evidence/v29.1/M1"),
    (34022425980, "robustness-validation-v29-1-M15", "reports/evidence/v29.1/M15"),
)


def download(run_id: int, artifact: str, destination: Path) -> dict[str, object]:
    destination.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    token = env.get("GH_TOKEN") or env.get("GITHUB_TOKEN", "")
    if not token:
        raise RuntimeError("GH_TOKEN/GITHUB_TOKEN is required to collect Actions artifacts")
    env["GH_TOKEN"] = token

    command = [
        "gh", "run", "download", str(run_id),
        "--name", artifact,
        "--dir", str(destination),
    ]
    completed = subprocess.run(
        command,
        check=False,
        env=env,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "gh run download failed").strip()
        # Do not let a credential ever enter the persisted evidence manifest.
        detail = detail.replace(token, "[REDACTED]")
        return {
            "status": "unavailable",
            "files": [],
            "error": detail[:500],
        }

    files = sorted(str(path) for path in destination.rglob("*") if path.is_file())
    if not files:
        return {
            "status": "unavailable",
            "files": [],
            "error": "download command succeeded but the artifact contained no files",
        }
    return {"status": "collected", "files": files, "error": None}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    args = parser.parse_args()
    if not args.repo:
        raise SystemExit("GITHUB_REPOSITORY is required")

    manifest = {
        "schema": "forexai.evidence_collection.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "repository": args.repo,
        "sources": [],
        "policy": {
            "real_artifacts_only": True,
            "synthetic_generation": False,
            "oos_2026_downloaded": False,
            "missing_artifacts_are_not_pass": True,
        },
    }

    for run_id, artifact, rel_dest in SOURCES:
        dest = Path(rel_dest)
        result = download(run_id, artifact, dest)
        source = {
            "run_id": run_id,
            "artifact": artifact,
            "destination": str(dest),
            "status": result["status"],
            "files": result["files"],
            "file_count": len(result["files"]),
        }
        if result["error"]:
            source["error"] = result["error"]
            print(f"WARNING: artifact unavailable: {artifact} (run {run_id}): {result['error']}")
        manifest["sources"].append(source)

    out = Path("reports/evidence/evidence-collection-manifest.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
