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

- **Status (2026-12-09):** superseded for the schedule by ADR-12. The Worker has no cron now. The measurements below stay as the record of why a Worker-side loop was risky.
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

> Partly superseded by ADR-16: the Worker no longer calls a model, and Workers AI is no longer wired.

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

- **Decision:** 429 and 5xx are retried three times with 2 s, 4 s and 8 s backoff, then raised as a retryable error. The first version used two retries and 1 s and 2 s; ADR-13 changed it. Other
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

> Partly superseded by ADR-16: the manual `POST /api/run` route it describes was removed.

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
- **Decision (2026-12-09):** option 2, built as ADR-12. Option 1 stays available if the feed starts refusing GitHub runners too.
- **Next Action:** none for this ADR. ADR-12 lists the next actions for the ingest job.

## ADR-12: scheduled ingest runs on GitHub Actions and writes to D1 over REST

- **Decision (2026-12-09):** `.github/workflows/ingest.yml` runs `python -m review_triage.runner` every 6 hours at minute 23. The runner runs the pipeline that the manual `POST /api/run` route used to start, and that route is gone (ADR-16). It reaches D1 through `RestDatabase` (`infra/d1_rest.py`), which has the binding's method surface, so `D1Store` and its contract tests do not change. The Worker has no cron. It serves the page and the digest.
- **Why:** the feed answered a GitHub runner with HTTP 200 (probe run 48215002505) and refused the Worker with 403 (ADR-11). Standard runners in public repositories are free, per [GitHub's billing docs](https://docs.github.com/en/billing/concepts/product-billing/github-actions), read 2026-12-09. Removing the Worker cron also removes the scheduled CPU risk in ADR-2.

| Option | Fixes the 403 | Cost | Unknowns | Next Action |
|---|---|---|---|---|
| Worker push endpoint: the runner POSTs fetched JSON to the Worker | Yes | Still a Worker run per app, and the Gemini call would run on the Worker too | Gemini from the Worker and CPU under Pyodide, both unverified | Rejected: puts the unverified part on the tightest limit |
| VPS proxy (ADR-11, option 1) | Yes | A server to run and patch | Its IP may be refused as well | Keep as the fallback |
| GitHub Actions and D1 REST (chosen) | Yes | One API token secret, and a second path to D1 | REST parameter types (see Risks) | Run once with `workflow_dispatch`, then check the `runs` row |

- **Risks:**
  - Apple may refuse GitHub's address range later. One 200 is one observation, not a guarantee.
  - GitHub can delay or drop scheduled runs under load. A public repo also disables schedules after 60 days with no repository activity ([GitHub docs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)). Re-enable the workflow in the Actions tab when that happens. The `runs` table shows the gap.
  - The REST reference types `params` as strings. The adapter sends numbers and null as JSON values. This is unverified until the first run. A rejected type fails the run with an error code and writes nothing.
  - The API token can write to D1. Scope it to the one account, with D1 Write only, and keep it only in Actions secrets.
  - The Gemini key is now in an Actions secret as well as the Worker secret. A rotation needs both.
- **Next Action:** create the scoped API token, set the secrets and variables listed in the README, then run `gh workflow run ingest.yml` and check the run and the `runs` table.

## ADR-13: retries, digest recovery, and a watchdog for the schedule

- **Decision (2026-12-09):**
  1. Gemini 429 and 5xx responses get three retries, waiting 2 s, 4 s and 8 s. One call can wait about 14 s in total.
  2. A digest that failed or was rejected is rebuilt on the next run, even when no new review arrived. Before, the
     digest ran only when something new was stored, so a failure on a quiet day stayed missing until new reviews came.
  3. A digest model failure logs the adapter's message, such as `gemini returned HTTP 503 after retries`. The run
     summary still stores only the error type name.
  4. A watchdog workflow (`watchdog.yml`, every 3 hours at first, now every 6 hours, see ADR-14) runs `review_triage.watchdog`. It fails when an allowlisted
     app has no successful run in the last 14 hours, or has never had one. GitHub emails the repository owner when a
     workflow run fails.
- **Why:** run 48218373089 stored 500 reviews and classified 19, but skipped the digest with `RuntimeError`. Replaying
  the same prompt on the same model succeeded 3 of 3 from a local machine, so the failure was transient. With the old
  gate, the digest would have stayed missing until new reviews came in. With no watchdog, a schedule that GitHub
  dropped produced no signal at all.
- **What it does not guarantee:**
  - GitHub can still delay or drop runs. The watchdog turns a gap into a failed check. It does not make the run happen.
  - A public repository disables scheduled workflows after 60 days with no repository activity ([GitHub docs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)).
    That stops both workflows, the watchdog included, so nothing reports the stop. Re-enable them in the Actions tab.
  - Apple may refuse GitHub runners at any time. The watchdog then reports a gap after 14 hours.
  - Gemini quota is not verified. The schedule makes about 120 classify calls a day with a batch of 20 (about 125 with the batch of 30 from ADR-14), plus digest calls and any retries.
    Check the quota in AI Studio.
  - The Cloudflare token expires after the period chosen when it was created (1 year in the setup). Rotate it before then.
- **Options considered:** a watchdog step inside the ingest job (rejected: when GitHub drops the schedule, the ingest job
  never starts, so it cannot report its own absence). A daily watchdog (rejected: a 14-hour limit could go unchecked
  for up to 24 hours).
- **Next Action:** if the watchdog fails, open its log, check that the ingest workflow is enabled, and check the last
  `runs` rows. Rotate the Gemini key and the Cloudflare token as planned.

## ADR-14: batch size, watchdog cadence and a data check, from measured volume

- **Decision (2026-12-09):**
  1. `CLASSIFY_BATCH` goes from 20 to 30 in `ingest.yml`. It was also in `wrangler.toml` until ADR-16 removed it there.
  2. The watchdog runs every 6 hours instead of every 3 (ADR-13 item 4 is updated here).
  3. The watchdog adds a data check. It fails when the newest review of an app is older than 48 hours, even when every
     job run is green.
  4. Classify calls are paused 4 s apart (`classify_interval_s`). The first run after the batch change put 30 calls
     back to back, and 2 of them ended in HTTP 429 after retries. The log now shows the cause for each failure.
- **Why (measured on D1, 2026-12-09):**
  - 500 stored reviews cover 2026-12-02 to 2026-12-07. That is about 90 reviews a day, or about 22 per 6-hour run.
  - The batch of 20 was below the inflow. Each run classifies the newest 20 pending reviews, and the rest wait behind
    an older backlog that the batch never reaches while the inflow stays above 20. The count was 461 pending of 500.
  - A batch of 30 drains the backlog at about 7.5 reviews per run, or about 30 a day. The backlog clears in about 15
    days. Calls to Gemini come to about 4 x 30 classify calls plus one digest call per run, about 125 a day.
  - Three-hourly runs of a check with a 14-hour threshold made 8 runs a day for no gain. Six-hourly keeps the worst
    detection at about 20 hours.
  - The job check cannot see a silent feed. The newest review was 34 hours old when measured, and a green job would
    have hidden that.
- **Risks and trade-offs:**
  - Gemini quota is not verified. If 429 errors appear in the logs, return the batch to 20 and accept a larger backlog,
    or check the billing and quota options in the cost notes.
  - The 48-hour data threshold is tuned to this app. Each low-volume app needs its own value. The allowlist holds one
    app now.
  - The 4 s pause is a guess at a safe rate, not a measured limit. The per-minute cap of the free tier is not in the
    public docs. Check it in AI Studio. A run with 30 calls and 4 s pauses takes about 2.5 minutes, well inside the
    15-minute job limit.
  - The data check counts `updated_at` from the feed. A review that is edited later can move the newest timestamp.
    That is acceptable for an alarm, but it can hide a quiet period for a few hours.
- **Next Action:** check the next two ingest runs. `classified` should be 30 and `failed` 0. Count the pending reviews
  again in D1 to confirm the backlog falls. Watch for 429 in the logs.

## ADR-15: deploy behind a switch, a digest check in the watchdog, retries on transport errors

- **Decision (2026-12-09):**
  1. `.github/workflows/deploy.yml` deploys the Worker after `ci` passes on `main`. It runs only when the repository
     variable `AUTO_DEPLOY` is `true`, and it uses its own secret, `CF_DEPLOY_TOKEN`, with Workers Scripts Edit on the
     account. The default is off. A deploy token can replace the code that serves the page, so turning the switch on
     is the user's call.
  2. The watchdog also fails when the latest successful run for an app could not build its digest because the model
     failed (`digest.skipped` starts with `model error`). Before this, a green job with a failed digest passed.
  3. `RestDatabase.send` retries transport errors (a dropped connection, a timeout) with the same waits as HTTP 429 and
     5xx: 1 s, then 2 s, then the error is raised. Before, one dropped connection ended the run.
  4. CI runs actionlint 1.7.12.25 over every workflow. The deploy pins workers-py 1.17.10, the version used for the
     manual deploys.
- **Why:**
  - The watchdog checked that runs happened and that reviews were fresh, but not that a run produced a digest. A run
    that saved reviews and then failed the digest step stayed green.
  - A transport error on one REST call failed the whole run, although the same call usually succeeds seconds later.
  - A deploy from `main` puts a credential in GitHub that can change the live Worker. Until the first deploy from
    Actions is seen to work, the switch keeps that path closed.
- **Risks and trade-offs:**
  - The deploy path has not run. Whether pywrangler works on an Actions runner, what scopes `CF_DEPLOY_TOKEN` needs,
    and whether a deploy keeps the Worker secrets are all unverified. The first run shows them.
  - Deploys do not run D1 migrations. A commit that needs a new table must have its migration applied by hand before
    the commit lands on `main`. Otherwise the new Worker queries a missing table and the digest route fails.
  - A retry can repeat a write the server already applied. The review insert is `INSERT OR IGNORE` and the updates
    set fixed values, so they are safe to repeat. `INSERT INTO runs` and `INSERT INTO digests` are not. A lost
    response can leave one extra `running` row or one extra digest. The digest route reads the highest `id`
    (`ORDER BY id DESC`), so an extra digest is harmless. An extra `running` row is a stuck row (see the open items).
  - The digest check fails every 6 hours while the model is down. That is the intent, but a Gemini outage then shows
    as a red run until the model recovers.
- **Next Action:** check the next scheduled ingest (06:23 UTC) and watchdog (06:41 UTC) on 2026-12-09. Then confirm the
  deploy job is skipped on the next green CI. To turn the deploy on, set `AUTO_DEPLOY` and `CF_DEPLOY_TOKEN`, push one
  commit, and read the deploy log for pywrangler or permission errors before leaving it on.

## ADR-16: the Worker holds no secrets, the manual run goes, and CI checks the bundle

> Partly superseded by ADR-18: the Worker now holds one secret, `GITHUB_DISPATCH_TOKEN`, and its cron starts the scheduled workflows.

- **Decision (2026-12-09):**
  1. The Worker serves the page and the digest and nothing else. `POST /api/run`, `RUN_TOKEN`, the Worker's model
     providers, the `[ai]` binding, and `AI_MODEL` are removed. The Worker reads one setting, `APPS`.
  2. `Settings` moves to `settings.py`, so the scheduled jobs no longer import the web layer. The bearer check
     (`app/auth.py`) goes with the route.
  3. Manual ingest is `gh workflow run ingest.yml`. It runs the same code and secrets as the schedule.
  4. CI runs on pushes to `main` and on pull requests, not on every branch push. A `worker` job vendors the packages
     and runs `wrangler deploy --dry-run`, which uploads nothing and needs no account. Dependabot watches `uv.lock`.
  5. Route errors go through exception handlers registered in one place. Routes raise, and they do not build
     error responses.
  6. `deploy.yml` deploys only the commit at the tip of `main`. An older CI run that finishes late skips the deploy.
- **Why:**
  - `POST /api/run` answered 502 on the Worker, because Apple refuses the Worker (ADR-11). The scheduled job did the
    same work with the same code, so the route was dead code that still held two secrets.
  - The Workers AI provider could not run in the ingest job, which supports only Gemini. It was a second model path
    that nothing ran.
  - A bundle that cannot build would fail only at deploy time. The dry run catches it on every push.
- **Verified on 2026-12-09:**
  - Redeployed version `42ee6c44`. The page returns 200, and the digest returns 200 for `389801252:us` and 403 for
    other apps. `POST /api/run` returns 404.
  - `RUN_TOKEN` and `GEMINI_API_KEY` deleted from the Worker. `wrangler secret list` returns an empty list.
  - `wrangler deploy --dry-run` lists two bindings only: `DB` and `APPS`. The bundle is 9.6 MiB, 2.4 MiB gzipped.
  - `pywrangler sync` vendors into `python_modules/`, which matches `.gitignore` and the ruff exclude.
  - Dependabot's `uv` ecosystem is supported (GitHub changelog, March 2025). The config is validated when GitHub
    reads it, and that has not been checked yet.
- **Risks and trade-offs:**
  - The old route answered 502 until the redeploy, and the two secrets stayed on the Worker in the meantime. Both
    are gone now, so the exposure is closed.
  - The tip check reads `main` through `gh api`. It has not run on a real runner yet.
  - Git history was rewritten on 2026-12-09 to drop the attribution trailers and the probe commit pair. Every commit
    SHA changed. Nothing in the repo referred to them.
- **Next Action:** check that the next scheduled ingest (06:23 UTC) and watchdog (06:41 UTC) still pass with the
  changed code. Check the Dependabot tab for a configuration error. Keep `AUTO_DEPLOY` off until one manual deploy
  has been read in full.

## ADR-17: FastAPI 0.166, strict types, and the Gemini parser reads model output only

- **Decision (2026-12-09):**
  1. FastAPI moves from 0.165.2 to 0.166.0 in `uv.lock`. The live Worker was redeployed as `df581409`, and its routes
     answer as before.
  2. The allowlist exception uses FastAPI's documented decorator form, `@app.exception_handler`. The type ignore is
     gone.
  3. mypy runs in strict mode without a global `ignore_missing_imports`. Only `workers`, `js`, and `pyodide` are exempt,
     by name, because they exist only inside the Workers runtime.
  4. The Gemini adapter takes text from `model_output` steps only. It used to read the last step, whatever its type.
     The Interactions reference says the answer sits in `steps[].content[].text` for `type: model_output` steps.
- **Why:**
  - The last-step rule breaks when the model's last step is not its answer. Filtering by type matches the contract.
  - The global ignore hid type errors in our own code, so it could hide a real bug.
- **Kept on purpose:**
  - No `response_model`. The digest comes out of the pipeline already verified, and a Pydantic pass on every digest
    request would add CPU on the Free plan. I have not measured that cost. OpenAPI is off, so the schema would not be
    published either.
  - No `Depends` for the store. The app is built once per isolate with its bindings, and a closure does the same job
    with less code.
  - An unknown app returns 403, not 422. An unknown app should look the same whether its id is well formed or not.
- **Risks and trade-offs:**
  - The `Api-Revision: 2026-05-20` header is not on the Interactions reference page read on 2026-12-09. Live runs worked
    with it, so the adapter keeps it until the create-interaction reference confirms it.
  - The FastAPI bump is proven on the Pyodide runtime only through the live routes above.
- **Next Action:** read the create-interaction reference for the `Api-Revision` header and the `store` default. Keep or
  drop the header on that evidence. Check the 06:23 UTC ingest.

## ADR-18: a Cloudflare Cron Trigger starts the scheduled workflows through workflow_dispatch

- **Decision (2026-12-09):**
  1. The Worker declares two cron triggers, `23 */6 * * *` and `41 */6 * * *`. Its `scheduled` handler maps each cron
     to a workflow in `dispatch.py` (`ingest.yml`, `watchdog.yml`) and sends
     `POST /repos/congtran18/app-review-triage/actions/workflows/{file}/dispatches` with `ref: main`.
  2. The token is a fine-grained PAT limited to this one repository, with Actions: Read and write. It is stored as the
     Worker secret `GITHUB_DISPATCH_TOKEN` and expires after 90 days.
  3. GitHub 429 and 5xx responses and transport errors are retried twice, with 2 s and 4 s backoff. Any other refusal
     fails at once. Error messages carry the HTTP status and never the token.
  4. The GitHub `schedule` trigger stays on `watchdog.yml` as a backstop. It leaves `ingest.yml` once the Cloudflare
     dispatch has run on schedule (see Verification).
  5. A missing token raises when the cron fires, so the Worker log names the cause.
- **Why:**
  - The GitHub schedule did not fire at 06:23 or 06:41 UTC on 2026-12-09. GitHub documents scheduled runs as
    best-effort, and a trigger outside GitHub does not depend on that.
  - `workflow_dispatch` needs a token with Actions write permission. This is the one secret added to the Worker, and
    ADR-16 had removed the last one.
- **Trade-offs:**
  - The Worker now holds a credential that can start runs on this repo. The scope is one repo and one permission, and
    GitHub can revoke the token at any time.
  - The PAT expires, and rotation is manual. Set a reminder for day 80, then run
    `npx -y wrangler@4.64.0 secret put GITHUB_DISPATCH_TOKEN`.
  - Dispatched runs use the default branch, the same as the schedule did.
- **Verification:**
  - Worker version `3a4ef8a4` lists both cron schedules. The secret was set on 2026-12-09.
  - Pending: the first dispatched ingest at 12:23 UTC. Confirm `event = workflow_dispatch` in `gh run list` and the JSON
    line the Worker logs from `scheduled`. A run can still fail at the feed (`FeedError`) while the dispatch succeeded.
    Those are two separate checks.
- **Next Action:** after the first dispatched run is confirmed, remove the `schedule:` block from `ingest.yml` and
  record the run ID here. If the dispatch fails, read the Worker log (it shows the status only) and the token's scope
  in GitHub.

## Open items that need a decision, not code

| Item | Why it matters | Next Action |
|---|---|---|
| Edited reviews are never refreshed | A fixed complaint stays in the digest | Decide: refresh and reclassify when `updatedAt` changes? |
| Minimum reviews per theme | One review can look like a trend | Decide the threshold (suggestion: 2) |
| Digest window | Brief says weekly, code uses the latest classified reviews | Decide the window |
| Free plan vs Paid | Decided: Free, measured. Free gives 10 ms CPU per invocation. The Worker has no cron now (ADR-12), so exceededCpu can only come from page and digest requests | Deploy, then count `exceededCpu` outcomes for a week. If they appear, switch to Paid or split the work (ADR-2) |
| Model provider | Gemini is the default (`gemini-3.5-flash-lite`), chosen on 9 live reviews. Workers AI was removed from the Worker (ADR-16). Accuracy per category is not measured | Hand-label about 150 reviews and report per-category precision and recall. Check quota and billing in AI Studio |
| Apple RSS terms | The feed is undocumented | Read the terms before a public repo or production use |
| Feed may have stopped | No review newer than 2026-12-07 16:58 UTC was stored by 2026-12-09 07:11 UTC. Four runs saw no new reviews, and the feed was not checked from outside the runner | Read `newestFeedUpdated` in the next run summaries. If it stays flat, compare with the App Store Connect count. The watchdog alarms after 48 h |
| Stuck `running` rows | A job killed mid-run leaves a `running` row. The 14 h freshness check still alarms, but the log does not name the row | Add a check for `running` rows older than 1 h if the alarm fires with no clear cause |
| Failure email | GitHub emails the owner about failed runs only when notifications are on. Not verified from here | User: confirm in GitHub notification settings |
| Scheduled workflows on a public repo | GitHub disables schedules on a public repo after 60 days with no repository activity | User: set a reminder at 45 days. Check with `gh workflow list --all` |
| Automatic deploy | `deploy.yml` exists and is off. It has not run | User: set `AUTO_DEPLOY` and `CF_DEPLOY_TOKEN` after reading the first deploy log (ADR-15) |
