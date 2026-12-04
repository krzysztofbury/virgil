# 0046: Page behaviour is wired without inline script

## Context

The Content Security Policy (`app/security_headers.py`) allows scripts only
from this origin or with the response's nonce: no `'unsafe-inline'` and no
`'unsafe-eval'`. So a template carries no inline event handler, Alpine is its
CSP build (which evaluates no code from attributes), and htmx trigger filters,
which htmx evaluates, are not available.

## Decision

- Templates mark elements with data attributes, and delegated listeners in
  `app/static/js/app.js` act on them:
  - `data-confirm` on a form or a button asks first, in the capture phase, so a
    refusal stops the event before htmx or the form's own submission sees it;
  - `data-auto-submit` sends its form when the page opens;
  - `data-navigate="/path/{value}"` goes to that address with the control's
    value;
  - `select[data-view-switch]` shows the `[data-view-for=<its id>]` block whose
    `data-view` is its value and hides the others;
  - `data-no-newline` makes Enter fire the `enter-save` event (an htmx trigger)
    instead of a newline;
  - `data-copy="#selector"` copies that element's text, for values to paste
    elsewhere such as Oura's redirect URI;
  - `data-validate` shows the browser's checks on the page: each invalid
    field's message under it, a summary beside the submit button
    (`[data-form-errors]`), and focus on the first invalid field;
  - `data-cycle-status`, `data-swipe`, `data-calendar-dialog` and
    `textarea.autosize` drive the daily toggles, swipe navigation, calendar
    dialogs and growing text areas.
- Every mutating form gets the CSRF token from the `csrf-token` meta tag on
  submit, including htmx forms without `method="POST"`.
- Anything past a simple Alpine expression is a component registered in
  `app/static/js/components.js`, which loads before the deferred Alpine. Where
  the CSP build refuses an expression (such as the assignment `x-model` would
  generate for a nested property), the component offers a method instead.

## Consequences

- A template adds behaviour by an attribute from this list, or by a new
  listener or component; never by `onclick`, an inline `<script>` without the
  nonce, or an htmx filter.
- These attribute names are a contract between `app/templates/` and
  `app/static/js/`; renaming one means changing both.
