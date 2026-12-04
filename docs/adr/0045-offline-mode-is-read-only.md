# 0045: Offline mode is read-only

## Context

Virgil runs behind a proxy (a Cloudflare Tunnel on the hosted instance, a NAS
or reverse proxy when self-hosted). The browser can report `online` while
Virgil itself is unreachable, and the proxy then answers for it. There is no
offline write queue, and the service worker (`app/static/service-worker.js`)
cannot keep pages: Cache Storage outlives the session cookie, so a cached
dashboard, medical data or a journal would stay readable after logout or on a
shared device.

## Decision

- The service worker caches `/static/` assets (cache-first, busted by the
  build version) and the public `/offline` page. Authenticated HTML is never
  cached; a page request that fails gets `/offline`.
- While Virgil is unreachable (`app/static/js/app.js`), every control that
  writes (a POST form, an `hx-post`, `hx-put`, `hx-patch` or `hx-delete`
  element) is disabled and a banner under the nav says why. Reading stays as it
  was. Only controls disabled this way are re-enabled later, never one the page
  disabled itself.
- Unreachable means the browser's `offline` event, a request that fails on
  the network, or a proxy answer for Virgil: 502, 504 and Cloudflare's 520 to
  530 (530 is a tunnel with no connection).
- Back means Virgil's own answer: a probe of `/livez` every 10 seconds, or any
  request Virgil answered. A proxy 5xx is not an answer. A redirect is a
  sign-in page in front of Virgil (the session expired), which a reload fixes
  and waiting does not, so the banner says to reload.
- A failed read reports nothing of its own (it lost nothing; the banner covers
  it). A write that no disabled control covered is refused before it leaves the
  page, with an error that nothing was saved.

## Consequences

- No write is ever lost silently or replayed later; the user retries by hand
  once the banner clears.
- A new kind of write control must be covered by the selectors in
  `writeControls`, or the submit guard is its only protection.
- Offline reading is limited to the page already open.
