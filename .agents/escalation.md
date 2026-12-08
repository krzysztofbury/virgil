# Escalation policy

Read by the `approver` role. A pull request that matches any item below goes
to the owner instead of merging on its own. The `retro` role proposes changes
to this file as pull requests; add what should have reached the owner, relax
what the owner keeps waving through, and give the reason in the PR.

## Always escalate

- Agent rules: `.agents/**`, `AGENTS.md` and `CLAUDE.md`. Agent rules and the
  policy that gates merges do not change without the owner.
- Authentication, sessions, CSRF, TOTP, rate limiting and security headers:
  `app/auth.py`, `app/csrf.py`, `app/rate_limit.py`,
  `app/security_headers.py`.
- How an API or MCP credential is read, checked or scoped: `authenticate`,
  `require_scope` and the database dependencies in `app/routers/api.py`,
  token creation and scopes, MCP authentication in `app/mcp_endpoint.py` and
  `mcp_server/**`. Also any new or changed endpoint or tool that writes data,
  or that reads data without the scope dependency its neighbours use.
- Storing or using a third-party credential: a password, token or session for
  an outside service, and the encryption around it.
- Per-account data isolation: `app/user_db.py`, `app/central_db.py`, and any
  route that chooses which database to open.
- Migrations that drop, rename or rewrite what exists: a dropped or renamed
  table or column, a table rebuild, an `UPDATE` or `DELETE` of existing rows,
  data moved between tables. Every central migration
  (`app/central_migrations/**`) and recovery or backup code
  (`app/recovery.py`). Migrations are one-way.
- Server settings, mail, alert webhooks, off-site copies, AI keys, analytics
  and feature-flag allowlists: `app/server_settings.py`, `app/config.py`,
  `FEATURE_FLAGS` in `app/db.py`.
- Deploy, release, CI and hosting: `.github/**`, `infra/**`,
  `scripts/deploy.py`, `scripts/materialize_ansible_host.py`, `Dockerfile*`,
  `docker-compose*.yml`, `RELEASE.md`.
- Dependencies: a new or removed direct dependency, a major version change,
  and the `exclude-newer` cutoff in `pyproject.toml`.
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
- Additive migrations in `app/migrations/**`: a new table, a new column that
  is nullable or has a default, a new index. The schema snapshot is
  regenerated in the same PR, and a test upgrades a database that already
  holds rows.
- New or changed read-only API endpoints and MCP tools behind the same scope
  dependency as their neighbours (`read`, or `sensitive` or `finance` for
  that data), with a test that a token without the scope is refused and a
  `security-auditor` PASS.
- A minor or patch update of an existing dependency inside the cutoff, with
  a `security-auditor` PASS.
- Tests and docs.
