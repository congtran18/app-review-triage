"""Settings read from the environment. The ingest job and the watchdog read APPS and CLASSIFY_BATCH. The Worker reads
APPS only, because it serves the page and the digest and never calls the model (ADR-16).

Kept apart from api.py so the scheduled jobs do not import the web layer."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from .app.apps import AppRef, parse_apps
from .config import LIMITS, Limits

# 50 calls paced 4 s apart take about 3.5 minutes, inside the ingest job's 15-minute limit.
MAX_CLASSIFY_BATCH = 50


@dataclass(frozen=True)
class Settings:
    apps: list[AppRef]
    limits: Limits = field(default=LIMITS)

    @classmethod
    def from_env(cls, env: Mapping[str, Any]) -> "Settings":
        limits = LIMITS
        if env.get("CLASSIFY_BATCH"):
            batch = int(env["CLASSIFY_BATCH"])
            if not 1 <= batch <= MAX_CLASSIFY_BATCH:
                raise ValueError(f"CLASSIFY_BATCH must be 1..{MAX_CLASSIFY_BATCH}, got {batch}")
            limits = replace(LIMITS, classify_batch=batch)
        return cls(apps=parse_apps(env.get("APPS")), limits=limits)
