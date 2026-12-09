"""Worker entry point at the root of src/, so the bundle contains the review_triage package next to it.

The logic lives in review_triage/entry.py. This file only re-exports the class Cloudflare looks for."""

from review_triage.entry import Default  # noqa: F401 - the runtime finds the WorkerEntrypoint class here
