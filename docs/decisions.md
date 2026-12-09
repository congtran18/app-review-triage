# Architecture decisions

Each entry records a decision, why it was made, and what would change it. Status is "verified" only when a check
was run against the real thing. Everything else is an assumption to confirm on deploy.

## ADR-1: Python Workers with FastAPI

- **Decision:** one Worker, FastAPI app behind `asgi.fetch`, pipeline code in plain Python.
- **Why:** the Python Workers runtime snapshots memory at deploy, so the cost of importing FastAPI and pydantic is
  paid at deploy time, not on each cold start (Cloudflare: [Python cold start improvements](https://developers.cloudflare.com/changelog/post/2025-12-08-python-cold-start-improvements/)).
- **Status:** the snapshot claim is from Cloudflare. The FastAPI handler path on the live runtime is unverified.
- **Would change it:** a deploy test that shows the request path costs more CPU than a hand-written router.

## ADR-2: one scheduled invocation runs every app

- **Decision:** the cron handler loops over all apps in `APPS`, one after another.
- **Why:** simplest code, one trigger, and the free plan allows only 5 cron triggers per account
  ([Cloudflare limits](https://developers.cloudflare.com/workers/platform/limits/)).
- **Risk:** the free plan allows 10 ms of CPU per HTTP request and 10 ms per Cron Trigger invocation
  ([Cloudflare limits](https://developers.cloudflare.com/workers/platform/limits/)). Our steady scheduled run measured
  15–21 ms on CPython, and the first run about 200–230 ms. Pyodide was not measured. Assumption: it is not faster
  than CPython. So the free plan will probably not finish the cron as written. Per the same page (read through a
  search summary, not opened), Paid gives a cron 30 s when it runs more often than hourly and 15 min when hourly or less.
  A killed invocation loses the rest of the apps. The run log shows a killed run as `running`, so the failure is
  visible, but the apps after it still do not run.

| Option | Fixes the coupling | Cost | Unknowns | Next Action |
|---|---|---|---|---|
| Keep one loop, move to Workers Paid | Raises the CPU and subrequest limits, not the coupling | Paid monthly fee (price not checked in this round) | Limits for scheduled handlers differ between sources | Decide with the user, then measure |
| One invocation per app, via Queues | Yes: each app gets its own budget | Queues free plan: 10,000 operations/day, counted per message ([Queues free plan](https://developers.cloudflare.com/changelog/post/2026-02-04-queues-free-plan/)) | Python consumer API not verified | Prototype on `wrangler dev` |
| One cron trigger per app | Yes | Uses up to 5 triggers on the free plan, shared with other Workers in the account | Whether `controller.cron` is exposed to Python | Check the Python scheduled signature first |

**Recommendation:** measure first. If one app's run fits inside 10 ms CPU, keep the loop. If not, prototype the
Queues option, which keeps the free plan.

## ADR-3: review key is (app_id, country, id)

- **Decision:** the D1 primary key is the composite `(app_id, country, id)`.
- **Why:** `MemoryStore` already keyed rows this way. The old schema keyed on `id` alone, so the same review id in
  two storefronts was silently dropped. The contract test `test_same_review_id_in_two_countries_is_stored_separately`
  covers this.
- **Status:** verified on SQLite. Not yet verified on D1.

## ADR-4: run log written before work starts

- **Decision:** `start_run` writes `running`, then `finish_run` writes `ok` or `error`.
- **Why:** a `try/except` cannot see a platform kill. A row that stays `running` is the only trace of that failure.
- **Next Action:** alert on rows that stay `running` for longer than one schedule interval. The alert channel is not
  built yet.

## ADR-5: a theme is shown only if every quote is verbatim

- **Decision:** the verifier drops any theme whose quote does not appear in the stored review text, after normalizing
  quotes and whitespace.
- **Why:** verbatim quotes are checkable. Paraphrases from the model are not.
- **Limit:** verbatim does not mean accurate or representative. A single review can still make a theme. Open product
  decision: minimum support per theme (see the README and the last review).

## ADR-6: review text is untrusted input

- **Decision:** prompts say the review text is data and must not be followed. Theme titles must be non-empty and
  must not contain a link. Categories must be one of the known set. Anything else is dropped with a reason.
- **Why:** titles and categories are shown publicly, and quote checks alone do not cover them.
- **Limit:** a model can still word a title badly. Only a human review or a fixed title list removes that.

## ADR-7: a run that gets no model answer is an error

- **Decision:** if at least 3 classify calls fail in transport and none succeeds, the run raises
  `ModelUnavailableError`. The run log records `error`, and `POST /api/run` answers 503.
- **Why:** before this, the run finished `ok` with zero classified reviews, and nothing showed the outage. The
  stored reviews stay pending, so the next run retries them.
- **Limit:** a model that answers with bad output for every review still stores those as `unclassified`. That is
  a bad answer, not an outage, so it is not an error.

## ADR-8: one guard for errors and headers, CSP by hash

- **Decision:** `GuardMiddleware` (pure ASGI) adds the security headers and turns an unexpected exception into a
  generic JSON 500. The CSP allows only the hashes of the page's inline script and style. It does not allow
  `unsafe-inline`.
- **Why:** Starlette's exception handlers re-raise after responding, so the message reached the runtime. The
  hashes come from the page text, and a test compares them with the served HTML.
- **Status:** verified with TestClient. Not verified in a real browser. If the page script stops running after a
  deploy, check the hash first.

## ADR-9: Gemini is the default provider, through the Interactions API

- **Decision:** classify and digest call `POST https://generativelanguage.googleapis.com/v1beta/interactions` with the key in the `GEMINI_API_KEY` secret, model `gemini-3.5-flash-lite`. `LLM_PROVIDER=workers_ai` switches to the Workers AI binding.
- **Why:** the owner chose AI Studio. Google's docs recommend the Interactions API for new projects. A search summary says `generateContent` is still supported. Both read on 2026-12-09.
- **Risks:**
  1. Free-tier data use. Unpaid services may use prompts and responses to improve products, and human reviewers may read them. Whether a billed key counts as paid is not settled in the terms read so far.
  2. Quota. Per-model free limits are not in the public docs. The estimate is about 84 requests per app per day, which may be too many for a low free daily cap.
  3. Status conflict. One source says Interactions is Generally Available from June 2026, another says Beta.
  4. Temperature. Not set. Gemini 3.6 and later ignore it, so classification is less repeatable than the Workers AI path at temperature 0.
  5. Response shape. Checked live on 2026-12-09 with `gemini-3.5-flash-lite`: 9 of 9 replies parsed. The same run
     produced no usable output from `gemini-3.8-flash` or `gemini-4-hydrogen` (see ADR-10).
- **Next Action:** check quota and billing in AI Studio, run one app, and confirm `classified` is above 0 in the run log.

## ADR-10: provider errors are retried only when a retry can help

- **Decision:** 429 and 5xx are retried twice with 1 s and 2 s backoff, then raised as a retryable error. Other
  non-200 statuses raise `ModelConfigError`, which stops the run at once. A missing key skips the scheduled run
  with a logged reason. Providers are registered in a table in `entry.py`.
- **Why:** a bad key or an unknown model id never fixes itself. Retrying it wastes the run and hides the cause.
- **Limit:** transport errors (network failures) are not retried inside the adapter. The pipeline keeps the review
  pending, so the next run retries it. Retry-After headers are not read, because the injected transport returns
  only the status and body.
- **Measured 2026-12-09:** `gemini-3.8-flash` had 503s and timeouts (mean 22.9 s). `gemini-4-hydrogen` returned no
  text for 7 of 9 reviews. Cause not established: the output budget is 120 tokens, and a reasoning model may use it
  before writing text. Not tested with a larger budget.

## ADR-11: Apple's RSS feed refuses requests from the Worker

- **Finding (2026-12-09):** `GET https://itunes.apple.com/.../customerreviews/...` returns HTTP 403 for the deployed
  Worker, with explicit `User-Agent` and `Accept` headers. The same URL works from a local machine (`smoke_rss.py`).
  The 403 comes from Apple's side or from how the Worker's requests reach it. This is not confirmed, because the
  Worker cannot be tested from another network.
- **Effect:** `POST /api/run` returns 502 `review feed unavailable`. Scheduled runs fail the same way, and no reviews
  are stored. The page and the digest route still work.
- **Options:**
  1. A small proxy outside Cloudflare (a VPS you control) fetches the feed and returns the JSON to the Worker. Cost:
     the VPS, plus a secret shared between the two. Keeps the pipeline in the Worker.
  2. Run the ingest step on a schedule from a machine that can reach the feed, and write rows to D1 through the
     Cloudflare API. Cost: more code, and the pipeline splits in two.
  3. Accept the limit and use the app only for manual runs from a machine that can reach the feed. Cost: no automation.
- **Next Action:** choose an option. Option 1 is the smallest change if a VPS is already available.

## Open items that need a decision, not code

| Item | Why it matters | Next Action |
|---|---|---|
| Edited reviews are never refreshed | A fixed complaint stays in the digest | Decide: refresh and reclassify when `updatedAt` changes? |
| Minimum reviews per theme | One review can look like a trend | Decide the threshold (suggestion: 2) |
| Digest window | Brief says weekly, code uses the latest classified reviews | Decide the window |
| Free plan vs Paid | Decided: Free, measured. Free gives 10 ms CPU per invocation | Deploy, then count `exceededCpu` outcomes for a week. If they appear, switch to Paid or split the apps (ADR-2) |
| Model provider | Gemini is the default (`gemini-3.5-flash-lite`), chosen on 9 live reviews. Workers AI stays as `LLM_PROVIDER=workers_ai`. Accuracy per category is not measured | Hand-label about 150 reviews and report per-category precision and recall. Check quota and billing in AI Studio |
| Apple RSS terms | The feed is undocumented | Read the terms before a public repo or production use |
