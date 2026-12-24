# Escalation policy

Read by the `approver` role. A pull request that matches any item below goes
to the owner instead of merging on its own. The `retro` role proposes changes
to this file as pull requests; add what should have reached the owner, relax
what the owner keeps waving through, and give the reason in the PR.

## Always escalate

- Agent rules: `.agents/**`, `AGENTS.md` and `CLAUDE.md`. Agent rules and the
  policy that gates merges do not change without the owner.
  Exception: a `.agents/audit-baseline.json` whose counts only go down compared
  with `main` does not escalate; an entry removed because its count reached
  zero is a count going down. A raised count, an added file or any other
  change to the baseline escalates.
- Authentication, sessions, CSRF, TOTP, rate limiting and security headers:
  `app/auth.py`, `app/csrf.py`, `app/rate_limit.py`,
  `app/security_headers.py`.
- How an API or MCP credential is read, checked or scoped: `authenticate`,
  `require_scope` and the database dependencies in `app/routers/api.py`,
  token creation and scopes, MCP authentication, credential and transport
  code in `app/mcp_endpoint.py` and `mcp_server/**`. Also any new or changed
  endpoint or tool that writes data, or that reads data without the scope
  dependency its neighbours use. A new read-only tool that only forwards to a
  REST route follows the read-only item under "May merge without the owner",
  in either MCP entry point.
- Storing or using a third-party credential: a password, token or session for
  an outside service, and the encryption around it.
- Per-account data isolation: `app/user_db.py`, `app/central_db.py`, and any
  route that chooses which database to open. App wiring in `app/main.py`
  (middleware, mounts, startup).
- Every change under `app/migrations/**` that is not an additive migration as
  listed below: a dropped or renamed table or column, a table rebuild, a seed,
  a backfill, a trigger or view, any `INSERT`, `UPDATE` or `DELETE`, data
  moved between tables, a `UNIQUE` index on a table that already exists.
  Every central migration (`app/central_migrations/**`). Migrations are
  one-way.
- Recovery, backup, off-site copies and import: `app/recovery.py`,
  `app/services/backup.py`, `app/services/offsite.py`,
  `app/services/data_transfer.py`.
- Server settings, mail, alert webhooks, off-site copies, AI keys, analytics
  and feature-flag allowlists: `app/server_settings.py`, `app/config.py`,
  `FEATURE_FLAGS` in `app/db.py`.
- Deploy, release, CI and hosting: `.github/**`, `infra/**`,
  `scripts/deploy.py`, `scripts/materialize_ansible_host.py`, `Dockerfile*`,
  `docker-compose*.yml`, `RELEASE.md`.
- Dependencies and tooling: any change to `pyproject.toml` other than the
  version bound of an existing dependency (so the `exclude-newer` and
  `exclude-newer-package` cutoffs, `required-version`, Ruff and Bandit
  settings all escalate); a new or removed direct dependency; a `uv.lock`
  change outside the update rule below. Checks and their baselines:
  `.pre-commit-config.yaml`, `.secrets.baseline`, `scripts/audit_ratchet.py`.
- Legal and public copy about the service: `app/legal.py`, privacy, terms,
  pricing or limits, and `SECURITY.md`.
- Anything that needs a production run (deploy, Ansible, SSH, Settings >
  Server change); the PR merges only after the owner approves that run.
- A review that passed with a doubt it asks the owner to settle.

## May merge without the owner

When every review passed on the same head, CI is green and nothing above
applies:

- UI templates, styles and translations (`app/templates/**`, `app/static/**`,
  `app/locale/**`) with a browser check recorded in the PR.
- Features and fixes in routers and services outside the paths above, with
  tests.
- Additive migrations in `app/migrations/**`, and nothing else in the
  migration: a new table, a new column that is nullable or has a constant
  default, a non-unique index, or a `UNIQUE` index on a table the same
  migration creates. The schema snapshot is regenerated in the same PR, and a
  test upgrades a database that already holds rows.
- New or changed read-only API endpoints and MCP tools behind the same scope
  dependency as their neighbours (`read`, or `sensitive` or `finance` for
  that data), with a test that a token without the scope is refused and a
  `security-auditor` PASS. When the neighbours do not settle which scope new
  data belongs under, escalate.
- A dependency update where every changed package in `uv.lock` was already
  locked, the lock adds and removes no package, each stays within its major
  version (within its minor for `0.x`), and `pyproject.toml` changes at most
  that package's version bound; with a `security-auditor` PASS.
- Tests and docs.
