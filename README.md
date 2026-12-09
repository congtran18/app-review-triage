# App Review Triage

Classifies public App Store reviews with an LLM, then builds a digest where **every theme must quote a review verbatim**. A theme whose quote does not match the stored text is dropped and reported as dropped. It is never shown.

Python 3.12, FastAPI, and Cloudflare Python Workers (Free plan target). Storage is D1. Classification uses Gemini (Workers AI is the alternative). Ingest runs every 6 hours on GitHub Actions, and the Worker serves the page and the digest (ADR-12).

## What it does

1. **Ingest.** Pages through the public Apple customer-reviews RSS feed, newest first. The feed exposes at most 10 pages (about 500 reviews) per app and country. Each run stops early once a page is already stored.
2. **Classify.** Each new review gets a category (`bug`, `feature_request`, `praise`, `complaint`, `other`) and a severity from 1 to 3. Output that is not valid JSON, or has an unknown value, is rejected. The review is marked `unclassified`, so it is not paid for again. Transport errors leave the review pending for the next run.
3. **Digest.** Actionable reviews (bug, complaint, feature request) are grouped into up to 5 themes. The verifier checks that each theme cites review IDs that exist, that the quote comes from one of those reviews, and that the quote appears verbatim after normalizing quotes and whitespace. If no theme passes, nothing is saved. A digest that failed or was rejected is rebuilt on the next run, even when no new review arrived (ADR-13).
4. **Serve.** `GET /api/digest?app=...&country=...` returns the latest verified digest. `GET /` shows it. Every response carries a Content-Security-Policy and related security headers.
5. **Run log.** Each run writes one row to `runs`, successful or failed, with its counts or the error type. A feed failure returns HTTP 502 from `POST /api/run`. The scheduled run on GitHub Actions writes the same rows through the REST API.

## Layout

```
src/review_triage/
  config.py          limits and category list, in one place
  domain/            pure logic, no I/O: classify, digest rules, text helpers
  ingest/rss.py      Apple RSS parsing and paging (transport injected)
  infra/store.py     MemoryStore (tests) and D1Store (Cloudflare)
  infra/d1_rest.py   the same D1 calls over the REST API, for the ingest job
  infra/llm.py       Gemini and Workers AI adapters
  app/               pipeline, app allowlist, bearer-token check
  api.py             FastAPI routes, auth, error shape
  entry.py           Cloudflare Python Worker entry point
  runner.py          scheduled ingest entry point, run by GitHub Actions
  watchdog.py        freshness check for the ingest, run by GitHub Actions every 6 hours
  web/page.py        the single HTML page
migrations/          D1 schema as numbered migrations, applied in order
.github/workflows/  ci.yml (checks and actionlint on every push), ingest.yml (every 6 hours), watchdog.yml (every 6 hours), deploy.yml (after a green CI on main, off until AUTO_DEPLOY is set)
tests/               pytest, mirrors the layout above, plus contract tests that run one check set on MemoryStore and on SQLite
scripts/smoke_rss.py live check against the real feed
```

## Known limits

- **Feed depth.** The feed gives at most about 500 recent reviews per app and country. A busy app that gets more than that between two runs (every 6 hours) loses the older ones.
- **CPU.** The free plan allows 10 ms of CPU per invocation. The Worker has no cron now (ADR-12), so the limit applies to page, digest, and manual run requests. The scheduled ingest runs on GitHub Actions. ADR-2 keeps the measurements of the old Worker cron: 15–21 ms on CPython, so it would probably have hit the Free limit.
- **Free-tier data use.** Google's terms say unpaid services may use prompts and responses to improve products, and human reviewers may read them. Review text is public, but do not send anything private through a free key. Whether a key on a billed project is covered by the paid-tier rule is not settled in the terms read so far. Check the current terms before relying on it.
- **Untrusted input.** Review text reaches the model. The prompts say so, and the verifier checks quotes, titles, and categories. That reduces prompt-injection risk. It does not remove it, so a theme title is a model's wording and not a fact.
- **Schedule.** GitHub runs the ingest every 6 hours. GitHub can delay or drop runs, and it disables schedules on a public repository after 60 days with no activity. The watchdog reports a gap longer than 14 hours in ingest runs, a feed with no review newer than 48 hours, or a latest successful run whose digest failed on a model error, as a failed run (ADR-13, ADR-14, ADR-15). It does not make the missing run happen.
- **Verbatim is not accurate.** A quote can be exact and still be one review out of a hundred. The digest does not yet require a minimum number of reviews per theme.

## Run the tests (no network, no account)

```bash
uv venv --python 3.12 .venv
uv sync --locked --extra dev
.venv/bin/python -m pytest --cov
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
```

236 tests pass. Coverage of `src/review_triage` is 100% for lines and branches, and the run fails below that (`fail_under` in `pyproject.toml`). `.github/workflows/ci.yml` runs the same checks on every push from the lock file, and actionlint on the workflow files. The tests cover URL building, parsing of a real feed sample, paging limits, retries, early stop, failure behavior, classification parsing, quote verification, the pipeline with a stub model, the D1 store against a fake binding, the D1 REST binding against the same SQLite schema including retries on transport errors, the ingest job end to end with fakes, the Worker entry point against stubbed runtime modules, the watchdog freshness and digest checks, the Worker and workflow settings agreeing, the allowlist, the token check, and the HTTP routes. Ruff and mypy (strict) pass on `src`.

## Check the live feed

```bash
.venv/bin/python scripts/smoke_rss.py 389801252 us
```

This fetches the real feed and runs the full pipeline on the live reviews. The model is a deterministic stub, so the output shows the verifier on real text, not model quality.

## Deploy

Two parts share one D1 database. The Worker serves the page and the digest. GitHub Actions runs the ingest every 6 hours (ADR-12).

Status on 2026-12-09: the Worker is deployed, D1 is migrated, and the digest route answers. The ingest variables and secrets are set. Manual ingest runs write to D1 over REST (run 48221044791 classified 30 reviews, 0 failed). The first scheduled runs are due at 06:23 UTC (ingest) and 06:41 UTC (watchdog) and have not been seen yet.

### 1. Worker

Wrangler is pinned to 4.64.0 because the local Node is 22.11, and newer Wrangler needs Node 22.12 or later.

```bash
npx -y wrangler@4.64.0 login
npx -y wrangler@4.64.0 d1 migrations apply app-review-triage --remote
npx -y wrangler@4.64.0 secret put RUN_TOKEN       # bearer token for POST /api/run
npx -y wrangler@4.64.0 secret put GEMINI_API_KEY  # AI Studio key, used only by POST /api/run
uvx --from workers-py==1.17.10 pywrangler deploy
```

`POST /api/run` on the deployed Worker answers 502 `review feed unavailable`, because Apple refuses the Worker (ADR-11). Use it only after the feed path changes. The scheduled run does not depend on it.

### 2. Ingest on GitHub Actions

The repo is public, so standard runners are free. Set these once. The account id comes from `npx -y wrangler@4.64.0 whoami`.

```bash
gh variable set CF_ACCOUNT_ID --body "<account id>"
gh variable set CF_D1_DATABASE_ID --body "451bd718-767b-4a10-a0e3-5f359ad22f3f"
gh secret set GEMINI_API_KEY        # paste when prompted
gh secret set CF_API_TOKEN          # paste when prompted; see below
```

Create `CF_API_TOKEN` in the Cloudflare dashboard under My Profile, API Tokens, Create Token, Custom token. Give it the D1 Write permission (the REST docs name it `D1 Write`; the dashboard may label it Edit) on the one account that owns the database. Paste it straight into `gh secret set` in your own terminal, so it does not pass through a chat or a shell history.

Then start a run and watch it:

```bash
gh workflow run ingest.yml
gh run watch
```

The `APPS`, `CLASSIFY_BATCH`, and `GEMINI_MODEL` values live in `wrangler.toml` and `.github/workflows/ingest.yml`, and `APPS` also lives in `.github/workflows/watchdog.yml`. Change them in every place. `tests/test_config_sync.py` fails the build if they differ.

The watchdog uses `CF_API_TOKEN` and the same variables, not the Gemini key. It runs every 6 hours on its own. Its first run is `gh workflow run watchdog.yml`.

### 3. Check

```bash
curl "https://<worker>/api/digest?app=389801252&country=us"
```

Before the first successful ingest this returns `{"digest": null}`. After it, the response holds the latest verified digest. A failed run shows its error type in the `runs` table and in the Actions log. Only the error type is logged, never the response body.

On the Workers AI path (`LLM_PROVIDER=workers_ai`), a 503 `model unavailable` usually means `AI_MODEL` is not a live model id. On the Gemini path, it means the model gave no usable answer on every attempt.

### 4. Automatic deploy (off by default)

`.github/workflows/deploy.yml` deploys the Worker after the `ci` workflow passes on `main` (ADR-15). It does nothing until you set the variable and the secret:

```bash
gh variable set AUTO_DEPLOY --body "true"
gh secret set CF_DEPLOY_TOKEN       # paste when prompted
```

Create `CF_DEPLOY_TOKEN` as its own Cloudflare token, not the D1 token, with the Workers Scripts Edit permission on the account (the dashboard label may differ). Any value of `AUTO_DEPLOY` other than `true` turns the deploy off again. The deploy does not run D1 migrations, so apply a migration by hand before the commit that needs it reaches `main`.

This path has not run yet. Read the first deploy log before you leave it on.

## Not verified yet

- **Migrations.** `wrangler d1 migrations apply` is the documented Wrangler flow. Confirm the command and its `--remote` flag on the first deploy. The SQL itself runs on SQLite in the contract tests, which is a stand-in for D1.
- **Cloudflare deploy.** The Worker is deployed. The digest route reads D1 through the binding and returns `null` before the first run. Not yet verified on the platform: the write path through the binding, the Gemini call from the Worker, and `POST /api/run`. The tests for `entry.py`, `D1Store`, and `workers_ai_complete` use stubs and fakes, so they prove the wiring and the error handling, not the live binding.
- **Ingest on GitHub Actions.** Manual runs are verified: run 48221044791 wrote 30 classified reviews to D1 over REST (ADR-12). Not yet seen: a scheduled run, and whether Apple keeps answering GitHub runners (ADR-11). GitHub can delay or drop scheduled runs, and it disables schedules on a public repo after 60 days with no activity.
- **Automatic deploy.** `deploy.yml` has not run. Unverified: pywrangler on an Actions runner, the scopes `CF_DEPLOY_TOKEN` needs, and whether a deploy keeps the Worker secrets.
- **Failure alerts.** GitHub emails the repo owner about failed runs only if email notifications for Actions are on. Not checked from here.
- **Pydantic on Pyodide.** Pydantic comes in through FastAPI (not pinned directly), and it includes compiled code. Confirm that the pinned version loads in the Python Workers runtime. If it does not, run the same app on a VPS with uvicorn.
- **Model.** The default provider is Gemini through the Interactions API, with the key in the `GEMINI_API_KEY` secret. The model is `gemini-3.5-flash-lite`. On 9 live reviews on 2026-12-09 it returned valid JSON for 9 of 9, with a 0.8 s mean. Two larger models did not return usable output in the same run (ADR-10). Accuracy per category is not measured yet. Hand-label a sample before trusting a category. `LLM_PROVIDER=workers_ai` switches to Workers AI with no key.
- **Accuracy.** No labeled set exists yet. Hand-label about 200 reviews and report precision and recall per category before claiming any accuracy number.
- **Limits.** Workers Free allows 10 ms of CPU per invocation (see Known limits). Gemini free-tier quotas per model are not in Google's public docs, so read them in AI Studio. At the current settings one app makes about 125 model requests a day (batch 30, ADR-14). Classify calls are paused 4 s apart, to stay under the per-minute cap. The cap's value is not verified. Each run is capped by `classify_batch` and `digest_max_reviews`.
- **Apple feed.** Checked live on 2026-12-08 for app 389801252 (US): `scripts/smoke_rss.py` fetched 500 reviews across 10 pages and the verifier kept 2 quotes and dropped 1 paraphrase. On 2026-12-09 the Worker got HTTP 403 and a GitHub runner got HTTP 200 for the same URL (ADR-11). The feed is public but not a documented API, so it can change without notice.
- **Not legal, medical, or financial advice.** It summarizes public reviews only.

## License

MIT. See [LICENSE](LICENSE).
