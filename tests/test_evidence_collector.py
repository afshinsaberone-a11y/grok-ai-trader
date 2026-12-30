from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agents import evidence_collector


def test_collector_writes_manifest_and_continues_after_missing_artifacts(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(
        evidence_collector,
        "SOURCES",
        (
            (101, "available-artifact", "reports/evidence/source-a"),
            (102, "expired-artifact", "reports/evidence/source-b"),
            (103, "available-artifact-2", "reports/evidence/source-c"),
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["evidence_collector.py", "--repo", "afshinsaberone-a11y/grok-ai-trader"],
    )

    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        destination = Path(command[-1])
        if len(calls) == 2:
            return subprocess.CompletedProcess(
                command, 1, stdout="", stderr="no valid artifacts found"
            )
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "evidence.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(evidence_collector.subprocess, "run", fake_run)

    assert evidence_collector.main() == 0
    assert len(calls) == 3

    manifest_path = tmp_path / "reports/evidence/evidence-collection-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["status"] for item in manifest["sources"]] == [
        "collected",
        "unavailable",
        "collected",
    ]
    assert manifest["sources"][1]["files"] == []
    assert manifest["sources"][1]["file_count"] == 0
    assert "no valid artifacts found" in manifest["sources"][1]["error"]
    assert manifest["policy"]["missing_artifacts_are_not_pass"] is True
    assert manifest["policy"]["synthetic_generation"] is False


def test_download_redacts_token_from_persisted_error(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 1, stdout="", stderr="request failed secret-token"
        )

    monkeypatch.setattr(evidence_collector.subprocess, "run", fake_run)

    result = evidence_collector.download(1, "missing", tmp_path / "artifact")
    assert result["status"] == "unavailable"
    assert result["files"] == []
    assert "secret-token" not in result["error"]
    assert "[REDACTED]" in result["error"]
