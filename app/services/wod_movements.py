"""Map a parsed movement name onto a training_exercises row.

A movement the user already trains resolves to their existing row untouched.
One that only appears in a WOD is created with ad_hoc = 1: it keeps its history,
volume and PB contribution, but never shows up in the daily protocol form.

An alias from exercise_aliases resolves to the movement it names.

A name absent from the exercise library and its aliases resolves to None and creates nothing —
that is the guard that stops the exercise catalogue from filling with the
model's spelling variants.

M1 (2026-07-30 review): an existing training_exercises row that happens to be
archived is still matched and reused, not skipped — and is un-archived in the
process. The user just logged a workout containing this movement, so "retired"
is no longer an accurate description of it; leaving it archived while a fresh
WOD keeps feeding its Volume/PB aggregates (neither of which filter on
`archived`) is the incoherent state the review flagged. Reusing the row
without un-archiving it would silently reattach history to a row the protocol
form still hides, with no way for the user to notice.
"""

import logging

from app.services.movement_vocab import canonical_name

logger = logging.getLogger(__name__)


async def resolve_movement(db, name: str) -> int | None:
    """training_exercises.id for `name`, creating an ad-hoc row when needed."""
    clean = (name or "").strip()
    if not clean:
        return None

    existing = await db.execute_fetchall(
        "SELECT id, archived FROM training_exercises WHERE lower(name) = lower(?) LIMIT 1", (clean,)
    )
    if not existing:
        # Why: history lives under the library movement's canonical name, not the alias typed ("T2B").
        canonical = await canonical_name(db, clean)
        if canonical and canonical.lower() != clean.lower():
            clean = canonical
            existing = await db.execute_fetchall(
                "SELECT id, archived FROM training_exercises WHERE lower(name) = lower(?) LIMIT 1", (clean,)
            )
    if existing:
        ex_id = existing[0]["id"]
        if existing[0]["archived"]:
            await db.execute("UPDATE training_exercises SET archived = 0 WHERE id = ?", (ex_id,))
            logger.info(
                "WOD movement %r matched an archived training_exercises row (id=%s) — reactivating it", clean, ex_id
            )
        return ex_id

    # Why: no tie-break: lower() folds as UNIQUE(name COLLATE NOCASE) does (ASCII only), so one row matches.
    lib = await db.execute_fetchall(
        "SELECT name, section, metric FROM exercise_library WHERE lower(name) = lower(?) AND archived = 0",
        (clean,),
    )
    if not lib:
        logger.info("WOD movement %r is outside the exercise library — not created", clean)
        return None

    row = lib[0]
    # Why: ad_hoc = 1 records that the row came from a note; nothing reads it, but it is provenance, not dead weight.
    # Why: this module only clears archived; Settings sets it on the exercise_library row.
    order_row = await db.execute_fetchall("SELECT COALESCE(MAX(display_order), 0) as m FROM training_exercises")
    next_order = (order_row[0]["m"] if order_row else 0) + 1
    cursor = await db.execute(
        """INSERT INTO training_exercises (name, section, metric, display_order, ad_hoc, notes)
           VALUES (?, ?, ?, ?, 1, 'Added from a WOD')
           ON CONFLICT(name COLLATE NOCASE) DO UPDATE SET archived = 0
           RETURNING id""",
        (row["name"], row["section"], row["metric"], next_order),
    )
    created_or_existing = await cursor.fetchone()
    assert created_or_existing is not None, "movement upsert must return an exercise id"
    return created_or_existing["id"]
