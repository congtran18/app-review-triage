"""The Worker (wrangler.toml) and the two scheduled workflows (ingest, watchdog) each set APPS and model settings.
If they differ, the Worker serves a digest for an app the job never ingested, or the watchdog checks the wrong app.
These checks fail the build instead. They also check that each workflow passes every setting its entry point
requires."""

import re
import tomllib
from pathlib import Path

import pytest

from review_triage.runner import REQUIRED as INGEST_REQUIRED
from review_triage.watchdog import REQUIRED as WATCHDOG_REQUIRED

ROOT = Path(__file__).resolve().parents[1]
SHARED = ("APPS", "CLASSIFY_BATCH", "GEMINI_MODEL")
WORKFLOWS = {
    "ingest.yml": INGEST_REQUIRED,
    "watchdog.yml": WATCHDOG_REQUIRED,
}


def _worker_vars() -> dict[str, str]:
    data = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    return {k: str(v) for k, v in data["vars"].items()}


def _workflow_text(name: str) -> str:
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def _workflow_value(text: str, key: str) -> str | None:
    match = re.search(rf'^\s*{key}:\s*"?([^"\n]+?)"?\s*$', text, re.MULTILINE)
    return match.group(1) if match else None


@pytest.mark.parametrize("name", sorted(WORKFLOWS))
def test_each_workflow_agrees_with_the_worker_on_the_shared_settings(name):
    worker = _worker_vars()
    text = _workflow_text(name)
    for key in SHARED:
        value = _workflow_value(text, key)
        if value is None:
            # The watchdog only needs APPS. Model settings belong to the ingest job.
            assert key != "APPS", f"APPS missing from {name}"
            continue
        assert value == worker[key], f"{key} differs between wrangler.toml and {name}"


@pytest.mark.parametrize("name", sorted(WORKFLOWS))
def test_each_workflow_passes_every_setting_its_entry_point_requires(name):
    text = _workflow_text(name)
    for setting in WORKFLOWS[name]:
        assert re.search(rf"^\s*{setting}:", text, re.MULTILINE), f"{setting} is not set in {name}"


def test_the_worker_has_no_cron_trigger():
    data = tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))
    assert "triggers" not in data
