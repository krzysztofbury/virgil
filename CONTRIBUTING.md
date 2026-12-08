# Contributing to Virgil

Coding agents start with [AGENTS.md](AGENTS.md): what counts as evidence, the
checks to run, and where production evidence is recorded.

## Setup

Use Python 3.15.2 (pinned in `.python-version`) and the uv version that
`required-version` in `pyproject.toml` names. That line is the one place the uv
version lives: uv refuses to run here under any other version, and
`tests/test_toolchain_pins.py` fails when the CI `setup-uv` steps or the
production image install a different one.

```bash
uv python install 3.15.2
uv sync --locked --extra dev --python 3.15.2
uv run --locked --extra dev pre-commit install
git switch -c your-change
```

Start the application with `uv run --locked python -m app`. The first account
is created at `/signup`. Local mode enables reload; production mode disables it.

## Required checks

```bash
uv run --locked --extra dev pre-commit run --all-files
uv run --locked --extra dev pytest -q -n auto
uv run --locked --extra dev python scripts/audit_ratchet.py check
uv lock --check --script mcp_server/virgil_mcp.py
uv run --locked --extra dev python scripts/check_mcp.py
```

`-n auto` spreads the suite over one pytest-xdist worker per CPU; every test
starts from its own database copy, so the order does not matter. Leave it off for
a single file or `-k` run, where starting the workers costs more than it saves.

`tests/test_browser_smoke.py` drives the dashboard, Daily, Training and Freedom
in Chromium on a seeded throwaway instance. Install a browser once with
`uv run --locked --extra dev playwright install chromium`, or point
`VIRGIL_TEST_BROWSER` at an installed one; without either it is skipped locally.
CI installs one and sets `VIRGIL_REQUIRE_BROWSER`, so there it cannot skip.

Install Node 22 for tests that execute the real picker JavaScript. Tests use
isolated databases, synthetic credentials, and bundled LiteLLM capability
metadata. Date-window fixtures must control the clock. Use the same locked
Ruff and Bandit through pre-commit; avoid separate global tool installations.

For container or startup changes, also qualify the actual image:

```bash
docker build -t virgil-check --build-arg GIT_SHA=local-check .
python3 scripts/check_image.py virgil-check
```

The smoke test owns uniquely named containers and volumes and removes them on
completion or interruption. It has no external network access and uses synthetic
account data. It also creates, verifies, and restores a recovery bundle, then
checks login against the restored account. Dependency audit commands are in
`.github/workflows/ci.yml`.

## Email in development

Set `VIRGIL_MAIL_BACKEND=log` and `VIRGIL_MAIL_FROM` to try sign-in links and invites
locally: each email, link included, is written to the server log instead of being
sent. Never use `log` in production. Tests use the `sent_mail` fixture, which
collects messages instead of sending them.

## English and Polish

Every user-facing string in the web app has a Polish translation (#152). Mark
text with `{{ _("...") }}` or `{% trans %}` in templates, `_()` (or `N_()` for a
module-level constant, translated with `_()` where it is shown) in Python, and
`gettext("...")` in our scripts. Then run
`uv run --locked --extra dev python scripts/i18n.py update` and fill in the new
entries in `app/locale/pl/LC_MESSAGES/messages.po`. The tests fail on an
untranslated or stale catalog. The REST API, MCP, logs and exports stay English.

## Evaluating the WOD parser

`evals/wod/` scores the WOD parser against synthetic notes with known answers
(#155). The scorer, the cases and the harness are tested in the normal suite
without any provider. A live run makes paid calls, so it never runs in `pytest`
or CI; it needs the provider's usual key variable and a spending cap:

```bash
ANTHROPIC_API_KEY=... uv run --locked --extra dev python -m evals.wod.run \
  --models anthropic/claude-haiku-4-5 --efforts low,medium --budget-usd 2
```

Give each model with its provider prefix. Prices come from LiteLLM's bundled
cost map, which lags new models: `--cost-map published` loads the current
published map instead (the run stops if it cannot), and
`--price openai/MODEL=IN/OUT` sets a price in USD per million input and output
tokens. The report names the price source. The run stops at once on a model it
has no price for, since the cap could not stop it; `--allow-unpriced` runs one
anyway. A timed-out call may still be billed, so it counts against the cap at
its worst case. A model whose key is refused is not run further, and no report
is written when every case errored.

It writes `docs/evals/wod-YYYY-MM-DD.md` and `.json`, with the effort each call
sent (or that LiteLLM dropped it for that model), the model that answered and whether the tree had uncommitted changes.
Commit both, then write the report's known failure modes from its failing cases.

A report's JSON keeps every model's raw response, so a change to the parser can
be measured without paid calls: answer each case with its recorded response
and score the parse again. Check first that the current parser reproduces the
recorded summary exactly. The result is measured on the cases the change was
written against, so the next live run is still the independent check.

Cases tagged `ambiguous` have a defensible second reading and get their own
rate. An equipment word in a note (barbell, sztanga, DB, KB, wall balls) sets
that equipment, also when it is part of the movement's name.

## Dependency changes

`pyproject.toml` records a fixed resolution cutoff. Advance it deliberately when
updating dependencies, then run `uv lock --upgrade`, `uv sync --locked --extra dev`,
the checks above, and the dependency audits. Pin or upgrade the MCP script through
`uv lock --script mcp_server/virgil_mcp.py`; its lock is independent of the app's.
Do not use an unlocked install in CI. Keep the uv version in CI and Docker aligned.

## Browser verification

Visible changes require a real browser check at desktop and mobile sizes. Check
both themes, keyboard access, error feedback, and HTMX updates. Source assertions
about CSS are supplementary evidence. Demo data is entirely fictional:

```bash
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export VIRGIL_CENTRAL_DB_PATH="$scratch/central.db"
export VIRGIL_INTERNAL_LLM_KEY=""
uv run --locked python scripts/seed_demo.py
uv run --locked python -m app
```

Stop the foreground server before the shell exits. Never point the seeder at
real data. Screenshots must contain only synthetic records.

The README screenshots are regenerated by one script, which seeds and serves its
own throwaway instance on another port and removes it afterwards:

```bash
uv run --with playwright --with pillow python scripts/screenshots.py --browser /usr/bin/chromium
# phone width, other pages, somewhere else:
uv run --with playwright --with pillow python scripts/screenshots.py --width 390 --out /tmp/shots goals dashboard
```

Without `--browser`, run `uv run --with playwright playwright install chromium` once.

## Database and domain changes

User migrations live in `app/migrations/`; central registry migrations live in
`app/central_migrations/`. Use the next numbered migration and test the supported
upgrade path with real SQLite. Preserve pre-migration snapshots and fail-closed
startup. Do not rewrite old migrations for existing installations.

Routes translate requests and responses. Exercise-library writes use
`app/services/library.py`; goal writes use `app/services/goal_data.py`.
Keep validation, transaction boundaries, and rollback in the owning service.

Use [docs/recovery.md](docs/recovery.md) for whole-instance recovery and
[RELEASE.md](RELEASE.md) for versioning and publication. Update the changelog
when a feature or operational contract changes. Planned and open work lives in
[GitHub issues](https://github.com/krzysztofbury/virgil/issues), not in a roadmap
file: open an issue for a follow-up, and close it from the PR that does it.

## Submitting and reporting

Open a PR against `main` with the problem, resulting behavior, and validation.
Record what a production release or drill proved, and what it did not, in
[VERIFICATION.md](VERIFICATION.md), using
[the post-deploy template](docs/post-deploy-evidence.md) on the owning issue.
Keep private data and credentials out of code, fixtures, logs, and screenshots.
Report security problems using [SECURITY.md](SECURITY.md), not a public issue.
