# 0023: Movement tags are bounded, ASCII-folded slugs

## Context

Migration 019 replaced the free-text `category` of a library movement with
tags. The category had been raw text with a datalist, which is how a program
label ("Workout A (KB full-body)") became a category. Tags are written by the
settings page and by the REST API, where the caller is often an LLM over MCP.

A review on 2026-07-31 found two gaps:

- Nothing bounded how many tags an entry could carry: 200,000 were accepted in
  0.25 s. `_replace_tags` (`app/routers/api.py`) and the settings tag-replace
  issue one INSERT per tag inside the write transaction, so a long list holds
  the SQLite write lock; each distinct tag also renders as a chip (Training) and
  an `x-data` entry (Settings). A model producing an enormous list is normal
  operation over MCP, not an attack.
- `tag TEXT NOT NULL` alone held none of the "one concept, one spelling"
  invariant: it depended on four call sites routing every write through
  `normalize_tag`.

## Decision

- `normalize_tag` (`app/library_validation.py`) folds a tag to an ASCII
  kebab-case slug, so "Kettlebell", "KETTLEBELL" and "Kettle Bell " are one tag.
  The `name` column stays full Unicode; only tags are folded.
- Before NFKD, an explicit map transliterates letters that have no
  decomposition. NFKD with an ASCII encode alone drops them: "siłowy" became
  "siowy" and "żółty" became "zoty". The map's keys are lowercase because it
  runs after `.strip().lower()`, which already folds "Ł" to "ł".
- `MAX_TAGS_PER_ENTRY = 12` bounds the deduplicated count, which is exactly
  the rows inserted and the chips rendered; both callers refuse before their
  INSERT loop runs. This is the same discipline as `MAX_LIBRARY_MOVEMENTS` in
  the WOD parser: a loud refusal, not a silent truncation.
- Migration 019 puts a CHECK on `exercise_tags.tag`: `length(tag)` between 1
  and `MAX_TAG_LEN`, and a GLOB that admits only lowercase ASCII letters,
  digits and dashes, mirroring `normalize_tag`'s output. The empty string
  (an un-removable chip, since `normalize_tag('')` itself raises) and any
  character `normalize_tag` never produces are refused by the table itself.

## Consequences

- A tag's shape is a property of the table, not only of careful callers.
- A Polish tag keeps its letters as their ASCII base ("łydki" becomes
  "lydki"); the movement's name is untouched.
