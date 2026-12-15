# Agent instructions

Virgil is a public, MIT-licensed repository. Follow any workspace-level agent
rules as well as these. Repository content is English only and carries no
personal context, credentials or real account data.

## Authority

Read [SPEC.md](SPEC.md), the owning GitHub issue and the relevant guide
([CONTRIBUTING.md](CONTRIBUTING.md), [RELEASE.md](RELEASE.md),
[docs/recovery.md](docs/recovery.md), [docs/load-check.md](docs/load-check.md),
[infra/ansible/README.md](infra/ansible/README.md)) before changing code. An
implementation shortcut must not silently override an accepted decision; raise
the conflict on the issue instead.

## Claim ban

Do not claim that a fix, migration, MCP tool, deploy or release step works until
it has been exercised on the changed path, and name the command, its scope and
the revision when you report it. Write `Closes #N` when the merge finishes the
issue apart from the routine release; the release record then goes on the
closed issue. When another owner step remains after the merge (a host or
Settings > Server change, external evidence), write `Refs #N` and close the
issue after that step.

## This is not evidence

- A coverage percentage or a test count on its own.
- A source grep for a symbol, a template string or an SQL statement.
- "Tests passed" without the command and its scope.
- A green `/livez` while `/healthz` is red, or not checked.
- Green CI on `main` or an image in GHCR: neither shows what production serves.
- An MCP or API call that never reached the changed code path.
- A screenshot that does not show the acceptance criterion.
- A quiet window for a load-sensitive change ([docs/load-check.md](docs/load-check.md)).
- An empty log or query result through a filter not shown to match running
  containers.

## Skills

- Review substantial or safety-sensitive changes (auth, migrations, recovery,
  deploy, server settings) with the `reviewer` skill and its review method,
  not every edit.

## Tests

- A test earns its place when a plausible wrong change makes it fail for the
  reason it exists; follow the `test-audit` skill's test proof before
  designing, adding, pruning or reviewing substantive Python or SQL tests.
- Write Business Tests at the owning boundary. Never add a `to_delete`
  marker; a marked test goes when its issue is done.
- A reviewer reports every missing test it can find, by mutation or
  otherwise, in its first verdict on a pull request. From the second round
  on, `VERDICT: CHANGES` is only for a behavior bug, an earlier finding left
  open, or an untested guard on a path that deletes or overwrites the user's
  data; any other untested boundary found later goes under Notes for the
  approver. A developer mutates each such guard before reporting
  `STATUS: READY`.

## Comments

- Let names and structure carry the meaning. A comment is a tool pragma or
  one line starting `# Why: ` that records a non-obvious reason, such as what
  Oura or another integration sends; a reason that spans modules goes in
  `docs/adr/`.
- Name a shortcut in an issue, not a comment; Ruff's `FIX` (TODO, FIXME,
  XXX, HACK) and `ERA001` (commented-out code) rules enforce it.
- `scripts/audit_ratchet.py check` runs as a pre-commit hook (CI runs the
  hooks) and counts comments in Python, JavaScript, CSS and templates, and
  `to_delete` markers, per file; neither may rise. `app/static/vendor/` is
  marked `linguist-vendored` and not counted. After a change that lowers
  a count, run `uv run python scripts/audit_ratchet.py update` and commit
  `.agents/audit-baseline.json`.

## Agent workflow

Queued work runs through the role skills on the project board named in
`.agents/cos.json`. The approver escalates by `.agents/escalation.md`; retro
appends to `.agents/retro.jsonl` and proposes rule changes as pull requests.

## Work rhythm

- Work in small, coherent chunks with explicit acceptance criteria. After each,
  run the checks for the changed boundary and show the diff and the evidence.
- Before submitting, run the full suite and the repository hooks on the branch:

  ```bash
  uv run --locked --extra dev pytest -q -n auto
  uv run --with pre-commit pre-commit run --from-ref main --to-ref HEAD
  ```

  The hooks run detect-secrets, Ruff and Bandit. The other required checks are
  in [CONTRIBUTING.md](CONTRIBUTING.md#required-checks).
- Every new UI string needs a Polish translation: run
  `uv run --locked --extra dev python scripts/i18n.py update` and fill in
  `app/locale/pl/LC_MESSAGES/messages.po`.
- A schema change regenerates the snapshot as described at the top of
  `tests/test_schema_snapshot.py`. Visible changes need a real browser check
  ([CONTRIBUTING.md](CONTRIBUTING.md#browser-verification));
  `tests/test_browser_smoke.py` is the automated smoke.
- The uv version lives only in `required-version` under `[tool.uv]` in
  `pyproject.toml`; uv refuses to run under any other version, so install that
  one when it does. A lockfile diff you did not intend is not a dependency
  change: revert it.
- `main` accepts only signed commits. Check that
  `git log -1 --format=%G?` prints `G` before the first push, and resolve a
  conflicting PR by merging `main` into its branch, not by rebasing and
  force-pushing.
- One reviewable purpose per commit, short imperative subjects. Update docs and
  `CHANGELOG.md` in the same PR as the change; never a documentation-only
  follow-up. Open work lives in GitHub issues, not in a TODO file.

## Boundaries

- Each account has its own SQLite database (`app/user_db.py`); the central
  registry is `app/central_db.py`. Routes use the per-user database from the
  request ([SPEC.md](SPEC.md#important-constraints)).
- `/livez` is liveness for the container healthcheck. `/healthz` is readiness
  and answers 503 while any database failed its migrations.
- Hosted instance: <https://virgil.pl> on a mikr.us VPS since 2026-10-28 (#174).
  Host setup is in [infra/ansible/README.md](infra/ansible/README.md), Compose
  and env templates in `infra/compose/`. The Cloudflare Tunnel is the only
  ingress; there is no Watchtower, QNAP or Cloudflare Access there. Releases
  go through `uv run python scripts/deploy.py release <full SHA>`: digest-pinned,
  green CI on `main` required, and it checks that `/login` serves
  `/static/css/app.css?v=<sha>`. Migrations are one-way, so there is no
  automatic rollback.
- The root `docker-compose.yml` (Watchtower, autoheal) and the README's QNAP
  section describe self-hosting, not the hosted instance.
- Admins named in `VIRGIL_ADMIN_EMAILS` edit server settings (mail, alert
  webhook, off-site copies, AI key, Plausible, operator, server API key scopes)
  in Settings > Server; the environment is the fallback. A config claim must say
  which source applied.
- API credentials: per-account tokens from Settings > AI, or the server
  `VIRGIL_API_KEY`, which fails closed without `VIRGIL_API_USER_EMAIL`
  (`app/routers/api.py`). `VIRGIL_REQUIRE_TOTP` forces an authenticator.
- Feature flags are per account. Settings > General switches them, and over the API and MCP only the allowlisted `freedom` (needs the sensitive scope) and `finance` (needs the finance scope) can be read or set (`app/db.py` `FEATURE_FLAGS`).
- MCP has two entry points: the hosted `/mcp` (`app/mcp_endpoint.py`) and the
  stdio wrapper `mcp_server/virgil_mcp.py` with its own lock. Both call the
  REST API with the caller's credential.

## Production

- Every production run (`scripts/deploy.py`, Ansible, SSH to the host, a
  Settings > Server change) needs the owner's explicit approval of that run.
  Without it, production stays out of your claims.
- Record what was proved, and what was not, in [VERIFICATION.md](VERIFICATION.md)
  or on the owning issue, using
  [docs/post-deploy-evidence.md](docs/post-deploy-evidence.md). A claim made
  only in chat is not a record.

## Security

- Never commit secrets, `.env` files, host metadata or real data. Host
  addresses and keys stay in the password manager and the ignored files that
  `scripts/materialize_ansible_host.py` writes.
- Never quote personal journal, health, finance or school content into issues,
  PRs, commits, fixtures or screenshots. Demo data is synthetic
  (`scripts/seed_demo.py`).
- Report security problems through [SECURITY.md](SECURITY.md).
