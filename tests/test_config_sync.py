"""The Worker (wrangler.toml) and the two scheduled workflows (ingest, watchdog) each set APPS.
If they differ, the Worker serves a digest for an app the job never ingested, or the watchdog checks the wrong app.
These checks fail the build instead. They also check that each workflow passes every setting its entry point requires,
and that the Worker config holds no model or secret settings (ADR-16)."""

import re
import tomllib
from pathlib import Path

import pytest

from review_triage.runner import REQUIRED as INGEST_REQUIRED
from review_triage.watchdog import REQUIRED as WATCHDOG_REQUIRED

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = {
    "ingest.yml": INGEST_REQUIRED,
    "watchdog.yml": WATCHDOG_REQUIRED,
}


def _wrangler() -> dict:
    return tomllib.loads((ROOT / "wrangler.toml").read_text(encoding="utf-8"))


def _workflow_text(name: str) -> str:
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def _workflow_value(text: str, key: str) -> str | None:
    match = re.search(rf'^\s*{key}:\s*"?([^"\n]+?)"?\s*$', text, re.MULTILINE)
    return match.group(1) if match else None


@pytest.mark.parametrize("name", sorted(WORKFLOWS))
def test_each_workflow_agrees_with_the_worker_on_apps(name):
    value = _workflow_value(_workflow_text(name), "APPS")
    assert value is not None, f"APPS missing from {name}"
    assert value == _wrangler()["vars"]["APPS"], f"APPS differs between wrangler.toml and {name}"


@pytest.mark.parametrize("name", sorted(WORKFLOWS))
def test_each_workflow_passes_every_setting_its_entry_point_requires(name):
    text = _workflow_text(name)
    for setting in WORKFLOWS[name]:
        assert re.search(rf"^\s*{setting}:", text, re.MULTILINE), f"{setting} is not set in {name}"


def test_the_worker_has_no_cron_trigger():
    assert "triggers" not in _wrangler()


def test_the_worker_config_holds_only_the_allowlist_and_the_database():
    # The Worker never calls a model and holds no secrets (ADR-16). Anything added here must be a deliberate change.
    data = _wrangler()
    assert set(data["vars"]) == {"APPS"}
    assert "ai" not in data
    assert [b["binding"] for b in data["d1_databases"]] == ["DB"]
