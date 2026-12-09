# App Review Triage

Classifies public App Store reviews with an LLM, then builds a digest where **every theme must quote a review verbatim**. A theme whose quote does not match the stored text is dropped and reported as dropped. It is never shown.

Python 3.12, FastAPI, and Cloudflare Python Workers (Free plan target). Storage is D1. Classification uses Workers AI. A cron runs every 6 hours.

## What it does

1. **Ingest.** Pages through the public Apple customer-reviews RSS feed, newest first. The feed exposes at most 10 pages (about 500 reviews) per app and country. Each run stops early once a page is already stored.
2. **Classify.** Each new review gets a category (`bug`, `feature_request`, `praise`, `complaint`, `other`) and a severity from 1 to 3. Output that is not valid JSON, or has an unknown value, is rejected. The review is marked `unclassified`, so it is not paid for again. Transport errors leave the review pending for the next run.
3. **Digest.** Actionable reviews (bug, complaint, feature request) are grouped into up to 5 themes. The verifier checks that each theme cites review IDs that exist, that the quote comes from one of those reviews, and that the quote appears verbatim after normalizing quotes and whitespace. If no theme passes, nothing is saved.
4. **Serve.** `GET /api/digest?app=...&country=...` returns the latest verified digest. `GET /` shows it. Every response carries a Content-Security-Policy and related security headers.
5. **Run log.** Each run writes one row to `runs`, successful or failed, with its counts or the error type. A feed failure returns HTTP 502 from `POST /api/run`.

## Layout

```
src/review_triage/
  config.py          limits and category list, in one place
  domain/            pure logic, no I/O: classify, digest rules, text helpers
  ingest/rss.py      Apple RSS parsing and paging (transport injected)
  infra/store.py     MemoryStore (tests) and D1Store (Cloudflare)
  infra/llm.py       Workers AI adapter
  app/               pipeline, app allowlist, bearer-token check
  api.py             FastAPI routes, auth, error shape
  entry.py           Cloudflare Python Worker entry point
  web/page.py        the single HTML page
migrations/          D1 schema as numbered migrations, applied in order
tests/               pytest, mirrors the layout above, plus contract tests that run one check set on MemoryStore and on SQLite
scripts/smoke_rss.py live check against the real feed
```

## Known limits

- **Feed depth.** The feed gives at most about 500 recent reviews per app and country. A busy app that gets more than that between two runs (every 6 hours) loses the older ones.
- **CPU.** The free plan allows 10 ms of CPU per invocation, cron included. Our steady run measured 15–21 ms on CPython, so the scheduled run will probably hit the limit on Free. ADR-2 in `docs/decisions.md` lists the options.
- **Free-tier data use.** Google's terms say unpaid services may use prompts and responses to improve products, and human reviewers may read them. Review text is public, but do not send anything private through a free key. Whether a key on a billed project is covered by the paid-tier rule is not settled in the terms read so far. Check the current terms before relying on it.
- **Untrusted input.** Review text reaches the model. The prompts say so, and the verifier checks quotes, titles, and categories. That reduces prompt-injection risk. It does not remove it, so a theme title is a model's wording and not a fact.
- **Verbatim is not accurate.** A quote can be exact and still be one review out of a hundred. The digest does not yet require a minimum number of reviews per theme.

## Run the tests (no network, no account)

```bash
uv venv --python 3.12 .venv
uv sync --locked --extra dev
.venv/bin/python -m pytest --cov
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
```

165 tests pass. Coverage of `src/review_triage` is 100% for lines and branches, and the run fails below that (`fail_under` in `pyproject.toml`). `.github/workflows/ci.yml` runs the same checks on every push from the lock file. The tests cover URL building, parsing of a real feed sample, paging limits, retries, early stop, failure behavior, classification parsing, quote verification, the pipeline with a stub model, the D1 store against a fake binding, the Worker entry point against stubbed runtime modules, the allowlist, the token check, and the HTTP routes. Ruff and mypy (strict) pass on `src`.

## Check the live feed

```bash
.venv/bin/python scripts/smoke_rss.py 389801252 us
```

This fetches the real feed and runs the full pipeline on the live reviews. The model is a deterministic stub, so the output shows the verifier on real text, not model quality.

## Deploy on Cloudflare (not yet done)

Requires a Cloudflare account and Wrangler.

```bash
npx wrangler login
npx wrangler d1 create app-review-triage        # paste the database_id into wrangler.toml
npx wrangler d1 migrations apply app-review-triage --remote
npx wrangler secret put RUN_TOKEN               # used by POST /api/run
npx wrangler secret put GEMINI_API_KEY         # the AI Studio key for the model
npx wrangler deploy
```

Trigger a run by hand: `curl -X POST -H "Authorization: Bearer $RUN_TOKEN" "https://<worker>/api/run?app=389801252&country=us"`.

A healthy first run answers 200 with `classified` above 0. A 503 `model unavailable` means `AI_MODEL` is not a live model id. The `runs` table shows the error type for every failed run.

## Not verified yet

- **Migrations.** `wrangler d1 migrations apply` is the documented Wrangler flow. Confirm the command and its `--remote` flag on the first deploy. The SQL itself runs on SQLite in the contract tests, which is a stand-in for D1.
- **Cloudflare deploy.** `entry.py` and `wrangler.toml` follow Cloudflare's Python Workers docs but have not run on the platform. The import names, the fetch response API, and the D1 and AI binding calls in `D1Store` and `workers_ai_complete` are unverified until a first deploy. The tests for `entry.py`, `D1Store`, and `workers_ai_complete` use stubs and fakes, so they prove the wiring and the error handling, not the live binding.
- **Pydantic on Pyodide.** Pydantic comes in through FastAPI (not pinned directly), and it includes compiled code. Confirm that the pinned version loads in the Python Workers runtime. If it does not, run the same app on a VPS with uvicorn.
- **Model.** The default provider is Gemini through the Interactions API, with the key in the `GEMINI_API_KEY` secret. The model is `gemini-3.5-flash-lite`. On 9 live reviews on 2026-12-09 it returned valid JSON for 9 of 9, with a 0.8 s mean. Two larger models did not return usable output in the same run (ADR-10). Accuracy per category is not measured yet. Hand-label a sample before trusting a category. `LLM_PROVIDER=workers_ai` switches to Workers AI with no key.
- **Accuracy.** No labeled set exists yet. Hand-label about 200 reviews and report precision and recall per category before claiming any accuracy number.
- **Limits.** Workers Free allows 10 ms of CPU per invocation (see Known limits). Gemini free-tier quotas per model are not in Google's public docs, so read them in AI Studio. At the current settings one app makes about 84 model requests a day. Each run is capped by `classify_batch` and `digest_max_reviews`.
- **Apple feed.** Checked live on 2026-12-08 for app 389801252 (US): `scripts/smoke_rss.py` fetched 500 reviews across 10 pages and the verifier kept 2 quotes and dropped 1 paraphrase. The feed is public but not a documented API, so it can change without notice.
- **Not legal, medical, or financial advice.** It summarizes public reviews only.

## License

MIT. See [LICENSE](LICENSE).
