# 0025: How migration 019 survives a crash and keeps every tag

## Context

Migration 019 (`app/migrations/019_exercise_tags.py`) rebuilds
`exercise_library`: it merges same-name rows, turns `category` into tags, and
swaps in a new table. It was written when the runner did not wrap migrations in
a transaction of its own. Under aiosqlite's legacy isolation mode, DDL commits
on its own, while the first DML statement opens an implicit transaction that
the runner commits only after `up()` returns.

## Decision

- **Leftover table.** `up()` first runs `DROP TABLE IF EXISTS
  exercise_library_new`. A crash right after the CREATE (reproduced against a
  real v18 database) left that table committed while the `category` guard
  still saw the unmigrated original, so every restart re-entered the same path
  and the CREATE failed forever. `DROP ... IF EXISTS` was chosen over
  `CREATE TABLE IF NOT EXISTS` because a leftover table from a crash further
  into the INSERT loop could be partly filled, and reusing it would merge on
  top of stale rows instead of rebuilding from the untouched original.
- **Empty library.** With no rows, no INSERT opens a transaction, so the DROP
  and the RENAME of `exercise_library` autocommit separately; a crash between
  them leaves no table, which the `category` guard reads as "already
  migrated". 019 did not add its own `BEGIN IMMEDIATE` because production
  libraries are never empty (they hold `builtin = 1` rows, which cannot be
  deleted). The runner has since wrapped every migration in `BEGIN
  IMMEDIATE`, which closes this gap; the DROP stays for databases that crashed
  mid-way under the old runner. An earlier note that `BEGIN IMMEDIATE` would
  collide with the idempotency test's second `up()` was wrong: that call
  returns at the `category` guard first, which was verified by adding the
  BEGIN and running the suite.
- **Tags by row id.** Tags attach to each survivor through its INSERT's own
  `lastrowid`, not a lookup by name. The merge key was built with Python's
  Unicode-aware `str.lower()`, while SQLite's `lower()` (and `COLLATE
  NOCASE`) is ASCII-only: "ĆWICZENIE" matches the key "ćwiczenie" in Python
  but not in SQL, so a lookup by name would silently drop its tags. The
  survivor's name is stripped of stray whitespace for hygiene only; with row
  ids, no name transform can cause a tag to miss.
- **Long categories.** Categories were free text capped at 100 characters on
  both write surfaces, past the 40-character tag limit, so a long category is
  real data. The raw text is cut to `MAX_TAG_LEN` before normalising, since
  lowercasing, dashing, removing invalid characters and transliterating Polish
  letters never lengthen it. A few transliterations do (æ to "ae", ß to "ss"),
  so a category that still does not fit is dropped, as one of pure punctuation
  is, rather than aborting the whole migration over one row.

## Consequences

- 019 is already applied in production and is never edited; this record keeps
  why it looks the way it does.
