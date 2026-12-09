"""The Worker (wrangler.toml) and the ingest job (.github/workflows/ingest.yml) each set APPS and two model
settings. If they differ, the Worker serves a digest for an app the job never ingested, or the reverse. These checks
fail the build instead. They also check that the workflow passes every setting the runner requires."""

import re
import tomllib
from pathlib import Path

from review_triage.runner import REQUIRED

ROOT = Path(__file__).resolve().parents[1]
SHARED = ("APPS", "CLASSIFY_BATCH", "GEMINI_MODEL")


def _worker_vars() -> dict[str, str]:
    data = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    return {k: str(v) for k, v in data["vars"].items()}


def _workflow_text() -> str:
    return (ROOT / ".github" / "workflows" / "ingest.yml").read_text(encoding="utf-8")


def _workflow_value(text: str, key: str) -> str | None:
    match = re.search(rf'^\s*{key}:\s*"?([^"\n]+?)"?\s*$', text, re.MULTILINE)
    return match.group(1) if match else None


def test_worker_and_ingest_job_agree_on_the_shared_settings():
    worker = _worker_vars()
    text = _workflow_text()
    for key in SHARED:
        assert _workflow_value(text, key) == worker[key], f"{key} differs between wrangler.toml and ingest.yml"


def test_the_ingest_workflow_passes_every_setting_the_runner_requires():
    text = _workflow_text()
    for name in REQUIRED:
        assert re.search(rf"^\s*{name}:", text, re.MULTILINE), f"{name} is not set in ingest.yml"


def test_the_worker_has_no_cron_trigger():
    data = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    assert "triggers" not in data
