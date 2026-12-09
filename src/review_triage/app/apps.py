"""The app allowlist. Requests and cron runs may only touch apps listed here, which caps model spend.
Format of the APPS variable: "appId:country,appId:country". Country defaults to "us".

A malformed entry raises. Skipping it silently would switch an app off without any sign, which is worse than a
failed deploy."""

import re
from dataclasses import dataclass

_APP_ID_RE = re.compile(r"[0-9]{5,12}")
_COUNTRY_RE = re.compile(r"[a-z]{2}")


@dataclass(frozen=True)
class AppRef:
    app_id: str
    country: str


def parse_apps(raw: str | None) -> list[AppRef]:
    out: list[AppRef] = []
    for part in (raw or "").split(","):
        trimmed = part.strip()
        if not trimmed:
            continue
        app_id, _, country = trimmed.partition(":")
        country = country or "us"
        if not (_APP_ID_RE.fullmatch(app_id) and _COUNTRY_RE.fullmatch(country)):
            raise ValueError(f"invalid APPS entry {trimmed!r}: expected appId or appId:country")
        out.append(AppRef(app_id, country))
    return out


def is_allowed(apps: list[AppRef], app_id: str, country: str) -> bool:
    return any(a.app_id == app_id and a.country == country for a in apps)
