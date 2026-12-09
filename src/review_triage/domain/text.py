"""Text helpers shared by classification and digest verification."""

import json
import re
from dataclasses import dataclass
from typing import Any

# Typographic quotes are written as \u escapes so the source file stays plain ASCII.
_QUOTE_MAP = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)
_WHITESPACE = re.compile(r"\s+")
_JSON_OBJECT = re.compile(r"\{[\s\S]*\}")


def normalize_text(value: Any) -> str:
    """Maps curly quotes to ASCII and collapses whitespace before two strings are compared."""
    text = "" if value is None else str(value)
    return _WHITESPACE.sub(" ", text.translate(_QUOTE_MAP)).strip()


@dataclass(frozen=True)
class Parsed:
    ok: bool
    value: Any = None
    error: str = ""


def extract_json_object(raw: Any) -> Parsed:
    """Returns the first JSON object in model output, or an error. Never guesses."""
    if not isinstance(raw, str):
        return Parsed(False, error="model output is not a string")
    match = _JSON_OBJECT.search(raw)
    if not match:
        return Parsed(False, error="no JSON object in output")
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return Parsed(False, error="invalid JSON")
    return Parsed(True, value=value)
