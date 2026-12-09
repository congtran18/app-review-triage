"""Single static page. It shows the latest digest for one app from /api/digest.

Every value reaches the DOM through textContent, so no review text is parsed as HTML. The page has exactly one
<style> and one <script> block, with no style attributes, so the CSP hashes below cover all of its inline code."""

import base64
import hashlib

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>App Review Triage</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  :root {
    color-scheme: dark light;
    --bg: #0b1120; --surface: #111a2e; --surface-2: #182540; --line: #25344f;
    --text: #e7edf7; --muted: #a7b4cb; --focus: #93c5fd;
  }
  @media (prefers-color-scheme: light) {
    :root {
      --bg: #f5f7fb; --surface: #ffffff; --surface-2: #eef2f8; --line: #d7dfeb;
      --text: #0f172a; --muted: #4b5a70; --focus: #1d4ed8;
    }
  }
  /* One colour per category. Text carries the meaning too, so colour is never the only signal. */
  .cat-bug { --c: #fca5a5; }
  .cat-complaint { --c: #fdba74; }
  .cat-feature_request { --c: #93c5fd; }
  .cat-praise { --c: #86efac; }
  .cat-other { --c: #cbd5e1; }
  @media (prefers-color-scheme: light) {
    .cat-bug { --c: #b91c1c; }
    .cat-complaint { --c: #c2410c; }
    .cat-feature_request { --c: #1d4ed8; }
    .cat-praise { --c: #15803d; }
    .cat-other { --c: #475569; }
  }

  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  [hidden] { display: none !important; }
  :focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
  .skip {
    position: absolute; left: -9999px; top: 8px; z-index: 1; padding: 10px 14px; border-radius: 8px;
    background: var(--text); color: var(--bg); text-decoration: none; font-weight: 600;
  }
  .skip:focus { left: 12px; }

  .wrap { max-width: 960px; margin: 0 auto; padding: 36px 20px 64px; }
  .top { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 16px; margin-bottom: 28px; }
  .eyebrow { margin: 0 0 6px; color: var(--muted); font-size: 13px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
  h1 { margin: 0; font-size: clamp(1.6rem, 1.2rem + 1.4vw, 2.2rem); line-height: 1.15; letter-spacing: -.02em; }
  .app-meta { margin: 6px 0 0; color: var(--text); font-weight: 500; }
  .sub { margin: 8px 0 0; color: var(--muted); }
  .share-row { display: flex; align-items: center; gap: 10px; margin-top: 14px; color: var(--muted); font-size: 14px; }
  progress.share { flex: 1; height: 8px; min-width: 0; appearance: none; -webkit-appearance: none; border: 0; border-radius: 999px; overflow: hidden; background: var(--surface-2); }
  progress.share::-webkit-progress-bar { background: var(--surface-2); border-radius: 999px; }
  progress.share::-webkit-progress-value { background: var(--c); border-radius: 999px; }
  progress.share::-moz-progress-bar { background: var(--c); border-radius: 999px; }
  .share-pct { min-width: 4.5em; text-align: right; font-variant-numeric: tabular-nums; }
  .pill {
    margin: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 999px; background: var(--surface);
    color: var(--muted); font: 600 13px/1 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; white-space: nowrap;
  }

  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 36px; }
  .stat { background: var(--surface); border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px; }
  .stat-value { margin: 0; font-size: 1.85rem; font-weight: 700; line-height: 1.1; font-variant-numeric: tabular-nums; }
  .stat-label { margin: 6px 0 0; color: var(--muted); font-size: 14px; }

  .section-title { margin: 0 0 12px; color: var(--muted); font-size: 13px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }
  .chip {
    display: inline-flex; align-items: center; gap: 8px; min-height: 44px; padding: 0 16px; border: 1px solid var(--line);
    border-radius: 999px; background: var(--surface); color: var(--text); font: inherit; font-weight: 600; cursor: pointer;
  }
  .chip:hover { border-color: var(--muted); }
  .chip .n { color: var(--muted); font-weight: 500; font-variant-numeric: tabular-nums; }
  .chip[aria-pressed="true"] { background: var(--text); border-color: var(--text); color: var(--bg); }
  .chip[aria-pressed="true"] .n { color: var(--bg); }

  .card {
    background: var(--surface); border: 1px solid var(--line); border-left: 4px solid var(--c);
    border-radius: 14px; padding: 20px 22px; margin-bottom: 14px;
  }
  .card-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
  .badge {
    display: inline-block; padding: 4px 10px; border-radius: 999px; color: var(--c); font-size: 13px; font-weight: 700;
    background: color-mix(in srgb, var(--c) 16%, transparent);
  }
  .count { color: var(--muted); font-size: 14px; font-variant-numeric: tabular-nums; }
  .theme-title { margin: 12px 0; font-size: 1.2rem; line-height: 1.3; letter-spacing: -.01em; }
  blockquote { margin: 0; padding: 12px 16px; border-radius: 10px; background: var(--surface-2); font-style: italic; }
  blockquote p { margin: 0; }
  .cite { margin: 10px 0 0; color: var(--muted); font-size: 14px; }
  .rid { color: var(--text); font: 13px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .link {
    min-height: 44px; margin-top: 2px; padding: 10px 0; border: 0; background: none; color: var(--focus);
    font: inherit; font-weight: 600; cursor: pointer;
  }
  .ids { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 0; padding: 0; list-style: none; }
  .ids code {
    padding: 2px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface-2);
    font: 12px/1.6 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .notice {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
    padding: 18px 20px; border: 1px solid var(--line); border-radius: 14px; background: var(--surface);
  }
  .notice p { margin: 0; }
  .btn {
    min-height: 44px; padding: 0 18px; border: 1px solid var(--text); border-radius: 10px;
    background: var(--text); color: var(--bg); font: inherit; font-weight: 600; cursor: pointer;
  }
  .empty { margin: 0; color: var(--muted); }
  .skeleton {
    height: 132px; margin-bottom: 14px; border: 1px solid var(--line); border-radius: 14px;
    background: linear-gradient(90deg, var(--surface) 0%, var(--surface-2) 50%, var(--surface) 100%);
    background-size: 200% 100%; animation: shimmer 1.4s ease-in-out infinite;
  }
  @keyframes shimmer { from { background-position: 200% 0; } to { background-position: -200% 0; } }

  footer { margin-top: 44px; padding-top: 20px; border-top: 1px solid var(--line); color: var(--muted); font-size: 14px; }
  footer h2 { margin: 0 0 8px; color: var(--text); font-size: 15px; }
  footer ul { margin: 0; padding-left: 18px; }
  footer li { margin: 4px 0; }

  @media (max-width: 600px) {
    .wrap { padding: 24px 16px 48px; }
    .card { padding: 16px 18px; }
    .stats { grid-template-columns: 1fr 1fr; }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation: none !important; transition: none !important; scroll-behavior: auto !important; }
  }
</style>

<a class="skip" href="#main">Skip to the digest</a>
<div class="wrap">
  <header class="top">
    <div>
      <p class="eyebrow">Digest &middot; App Store reviews</p>
      <h1 id="title">App Review Triage</h1>
      <p class="app-meta" id="appmeta" hidden></p>
      <p class="sub" id="sub" role="status">Loading the latest digest&hellip;</p>
    </div>
    <p class="pill" id="pill" hidden></p>
  </header>

  <main id="main">
    <section class="stats" id="stats" aria-label="Digest summary" hidden></section>

    <section aria-labelledby="themes-title">
      <h2 class="section-title" id="themes-title">Themes</h2>
      <div class="toolbar" id="toolbar" role="group" aria-label="Filter themes by category" hidden></div>
      <div id="status" aria-live="polite"></div>
      <div id="themes">
        <div class="skeleton" aria-hidden="true"></div>
        <div class="skeleton" aria-hidden="true"></div>
      </div>
    </section>
  </main>

  <footer>
    <h2>How to read this page</h2>
    <ul>
      <li>A theme is a group of reviews about one topic. The model proposes the groups, and the reviews are the evidence.</li>
      <li>Each quote must match its source review word for word. A theme that fails the check is held back and never shown.</li>
      <li>The ingest job reads new reviews every 6 hours. The digest changes only when that job builds a new one.</li>
    </ul>
  </footer>
</div>
<noscript><div class="wrap"><p class="notice">This page needs JavaScript to show the digest.</p></div></noscript>

<script>
  'use strict';
  const LABELS = {
    bug: 'Bug', complaint: 'Complaint', feature_request: 'Feature request', praise: 'Praise', other: 'Other'
  };
  const params = new URLSearchParams(location.search);
  const app = params.get('app') || '';
  const country = (params.get('country') || 'us').toLowerCase();
  const state = { themes: [], filter: 'all', total: 0 };
  const COUNT = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });

  const $ = (id) => document.getElementById(id);
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  };
  const categoryOf = (theme) => (Object.prototype.hasOwnProperty.call(LABELS, theme.category) ? theme.category : 'other');
  const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');

  class HttpError extends Error {}

  function setStatus(message, retry) {
    const box = $('status');
    box.replaceChildren();
    if (!message) return;
    const note = el('div', 'notice');
    note.appendChild(el('p', null, message));
    if (retry) {
      const button = el('button', 'btn', 'Try again');
      button.type = 'button';
      button.addEventListener('click', load);
      note.appendChild(button);
    }
    box.appendChild(note);
  }

  function renderStats(digest) {
    const box = $('stats');
    box.replaceChildren();
    [
      [digest.payload.reviewCount, 'reviews considered'],
      [digest.kept, 'themes verified'],
      [digest.dropped, 'themes held back'],
    ].forEach(([value, label]) => {
      const card = el('div', 'stat');
      card.appendChild(el('p', 'stat-value', String(value)));
      card.appendChild(el('p', 'stat-label', label));
      box.appendChild(card);
    });
    box.hidden = false;
  }

  function renderToolbar() {
    const box = $('toolbar');
    box.replaceChildren();
    const counts = new Map();
    state.themes.forEach((t) => counts.set(categoryOf(t), (counts.get(categoryOf(t)) || 0) + 1));
    if (counts.size < 2) { box.hidden = true; return; }
    const options = [['all', state.themes.length], ...counts.entries()];
    options.forEach(([key, n]) => {
      const button = el('button', 'chip');
      button.type = 'button';
      button.appendChild(el('span', null, key === 'all' ? 'All' : LABELS[key]));
      button.appendChild(el('span', 'n', String(n)));
      button.setAttribute('aria-pressed', String(state.filter === key));
      button.addEventListener('click', () => { state.filter = key; renderToolbar(); renderThemes(); });
      box.appendChild(button);
    });
    box.hidden = false;
  }

  function themeCard(theme) {
    const cat = categoryOf(theme);
    const card = el('article', 'card cat-' + cat);
    const head = el('div', 'card-head');
    head.appendChild(el('span', 'badge', LABELS[cat]));
    head.appendChild(el('span', 'count', plural(theme.review_ids.length, 'review')));
    card.appendChild(head);
    card.appendChild(el('h2', 'theme-title', theme.title));
    if (state.total > 0) {
      const pct = Math.round((theme.review_ids.length / state.total) * 100);
      const row = el('div', 'share-row');
      const bar = el('progress', 'share');
      bar.setAttribute('max', String(state.total));
      bar.setAttribute('value', String(theme.review_ids.length));
      bar.setAttribute('aria-label', 'Share of reviews considered');
      row.appendChild(bar);
      row.appendChild(el('span', 'share-pct', pct + '% of ' + plural(state.total, 'review')));
      card.appendChild(row);
    }

    const quote = el('blockquote');
    quote.appendChild(el('p', null, '“' + theme.quote.text + '”'));
    card.appendChild(quote);

    const cite = el('p', 'cite', 'From review ');
    cite.appendChild(el('code', 'rid', String(theme.quote.review_id)));
    card.appendChild(cite);

    const ids = theme.review_ids.map(String);
    const list = el('ul', 'ids');
    list.hidden = true;
    ids.forEach((id) => list.appendChild(el('li', null)).appendChild(el('code', null, id)));
    const toggle = el('button', 'link', 'Show all ' + ids.length + ' review IDs');
    toggle.type = 'button';
    toggle.setAttribute('aria-expanded', 'false');
    toggle.addEventListener('click', () => {
      const open = list.hidden;
      list.hidden = !open;
      toggle.setAttribute('aria-expanded', String(open));
      toggle.textContent = open ? 'Hide review IDs' : 'Show all ' + ids.length + ' review IDs';
    });
    card.appendChild(toggle);
    card.appendChild(list);
    return card;
  }

  function renderThemes() {
    const box = $('themes');
    box.replaceChildren();
    const shown = state.themes.filter((t) => state.filter === 'all' || categoryOf(t) === state.filter);
    if (!shown.length) {
      box.appendChild(el('p', 'empty', 'No themes in this category for this digest.'));
      return;
    }
    shown.forEach((t) => box.appendChild(themeCard(t)));
  }

  // The name comes from the store lookup at build time. Without it, the page keeps the product name and the app id.
  function showAppInfo(app) {
    if (!app || !app.name) return;
    $('title').textContent = app.name;
    document.title = app.name + ' · App Review Triage';
    const parts = [];
    if (app.seller) parts.push(app.seller);
    if (typeof app.rating === 'number') {
      let text = 'Rated ' + app.rating.toFixed(1) + ' / 5';
      if (typeof app.ratingCount === 'number') text += ' by ' + COUNT.format(app.ratingCount) + ' people';
      parts.push(text);
    }
    $('appmeta').textContent = parts.join(' · ');
    $('appmeta').hidden = parts.length === 0;
  }

  function showDigest(digest) {
    state.themes = digest.payload.themes || [];
    state.total = digest.payload.reviewCount || 0;
    showAppInfo(digest.payload.app);
    state.filter = 'all';
    // The API timestamp has more fractional digits than some browsers accept, so keep whole seconds.
    const created = new Date(String(digest.createdAt).split('.')[0] + 'Z');
    $('sub').textContent = 'Built ' + created.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) +
      ' from the latest reviews.';
    renderStats(digest);
    renderToolbar();
    renderThemes();
    if (!state.themes.length) {
      $('themes').replaceChildren(el('p', 'empty', 'No theme passed verification in this digest.'));
    }
  }

  function load() {
    setStatus('');
    $('pill').textContent = app ? 'App ' + app + ' · ' + country.toUpperCase() : '';
    $('pill').hidden = !app;
    if (!app) {
      $('sub').textContent = 'No app selected.';
      setStatus('Add ?app=APP_ID to the address, for example ?app=389801252&country=us.', false);
      $('themes').replaceChildren();
      return;
    }
    $('sub').textContent = 'Loading the latest digest…';
    $('themes').replaceChildren(el('div', 'skeleton'), el('div', 'skeleton'));
    const query = new URLSearchParams({ app, country }).toString();
    fetch('/api/digest?' + query, { headers: { Accept: 'application/json' } })
      .then((r) => r.json().catch(() => ({})).then((body) => {
        if (!r.ok) {
          const message = r.status === 403
            ? 'This app is not in the allowlist of this deployment.'
            : (body.error || 'The server returned HTTP ' + r.status + '.');
          throw new HttpError(message);
        }
        return body;
      }))
      .then((body) => {
        $('themes').replaceChildren();
        if (!body.digest) {
          $('sub').textContent = 'No digest yet.';
          setStatus('The first digest appears after the next scheduled ingest run.', false);
          return;
        }
        showDigest(body.digest);
      })
      .catch((err) => {
        $('themes').replaceChildren();
        $('sub').textContent = 'The digest is not available right now.';
        const message = err instanceof HttpError ? err.message : 'Could not reach the server. Check your connection.';
        setStatus(message, !(err instanceof HttpError));
      });
  }

  load();
</script>
"""


def _csp_sha256(inline: str) -> str:
    digest = hashlib.sha256(inline.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


# The text between the tags is hashed exactly. An edit to the page changes the hash, and the CSP follows it.
SCRIPT_HASH = _csp_sha256(PAGE.split("<script>")[1].split("</script>", maxsplit=1)[0])
STYLE_HASH = _csp_sha256(PAGE.split("<style>")[1].split("</style>", maxsplit=1)[0])
