# 0041: The legal pages describe the hosted instance

## Context

`app/templates/legal/` holds the privacy policy and the terms (#179), each in
Polish and English, rendered through `legal_page.html`. They are written for
the virgil.pl instance, but the repository is public and anyone may run their
own instance from it.

## Decision

- The Polish pages (`privacy_pl.html`, `terms_pl.html`) are the primary text;
  the English pages are translations, and both languages change together.
- The operator's name, address and tax ID are not in the repository: they come
  from Settings > Server, Operator, so a self-hosted instance names its own
  operator and this repository names none.
- The privacy policy names the providers of the virgil.pl instance in sections
  7, 9, 11 and 14 (mikr.us, Cloudflare, the SMTP provider, Plausible), and
  section 5 states its required two-factor setting (`VIRGIL_REQUIRE_TOTP`).
  The server's AI provider is named from Settings > Server.
- The terms describe the virgil.pl instance: a free private beta, invite-only,
  with required two-factor in section 3, and the backups and AI providers it
  uses.

## Consequences

- Before publishing these pages for another instance, its operator replaces
  the providers and adapts the terms to that instance.
- A change to one language's page that is not made to the other is a defect.
