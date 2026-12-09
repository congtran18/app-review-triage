"""Single static page. It renders only the digest JSON returned by /api/digest and escapes every value."""

import base64
import hashlib

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>App Review Triage</title>
<style>
  body { font: 16px/1.5 system-ui, sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; color: #1c1c1e; }
  blockquote { border-left: 3px solid #ccc; margin: .5rem 0; padding-left: .75rem; color: #444; }
  .meta { color: #777; font-size: 14px; }
</style>
<h1>App Review Triage</h1>
<p class="meta" id="meta">Loading digest...</p>
<div id="themes"></div>
<script>
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const params = new URLSearchParams(location.search);
  const query = '?app=' + encodeURIComponent(params.get('app') || '') + '&country=' + encodeURIComponent(params.get('country') || 'us');
  const meta = document.getElementById('meta');
  fetch('/api/digest' + query)
    .then((r) => r.json())
    .then((d) => {
      if (d.error) { meta.textContent = d.error; return; }
      if (!d.digest) { meta.textContent = 'No digest yet.'; return; }
      const p = d.digest.payload;
      meta.textContent = 'Generated ' + d.digest.createdAt + ' from ' + p.reviewCount + ' reviews: ' +
        d.digest.kept + ' themes verified, ' + d.digest.dropped + ' dropped.';
      document.getElementById('themes').innerHTML = p.themes.map((t) =>
        '<h3>' + esc(t.title) + ' <span class="meta">(' + esc(t.category) + ', ' + t.review_ids.length + ' reviews)</span></h3>' +
        '<blockquote>&ldquo;' + esc(t.quote.text) + '&rdquo; <span class="meta">review ' + esc(t.quote.review_id) + '</span></blockquote>'
      ).join('');
    })
    .catch(() => { meta.textContent = 'Could not load the digest.'; });
</script>
"""


def _csp_sha256(inline: str) -> str:
    digest = hashlib.sha256(inline.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


# The text between the tags is hashed exactly. An edit to the page changes the hash, and the CSP follows it.
SCRIPT_HASH = _csp_sha256(PAGE.split("<script>")[1].split("</script>", maxsplit=1)[0])
STYLE_HASH = _csp_sha256(PAGE.split("<style>")[1].split("</style>", maxsplit=1)[0])
