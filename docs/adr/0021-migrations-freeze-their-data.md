# 0021: A migration freezes the data it writes

## Context

Migrations are one-way and run on every database, including ones that are
years behind. A migration that imports a live catalog (the paid LLM job kinds in
`app.services.llm_jobs`, the habit catalog in `app.services.habits`) would
write different data depending on when it runs.

## Decision

- A migration keeps its own copy of the data it writes, frozen at the version
  it shipped with (`_KINDS` in migrations 029 and 038, the habit in 034).
- The live module owns the current value. Where the two must agree (the job
  kinds a partial unique index on queued jobs covers), a test asserts that the
  frozen copy matches the live one, so growing the live tuple fails that test
  until a new migration rebuilds the index.

## Consequences

- A migration does what it did when it shipped, whatever the live code says.
- Changing a catalog that a migration copied means a new migration, never an
  edit to the old one.
