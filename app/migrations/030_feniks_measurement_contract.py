"""Sanitize clean Feniks days to match the measurement contract."""

import aiosqlite


async def up(db: aiosqlite.Connection) -> None:
    # Why: watched-only measurements must not stay hidden behind a clean outcome, so they move to the field the new contract shows.
    await db.execute(
        """UPDATE feniks_daily
           SET note = '[legacy clean measurement: ' ||
                COALESCE(CAST(minutes AS TEXT) || ' min', 'minutes not recorded') ||
                CASE WHEN edging = 1 THEN '; edging yes' ELSE '' END || '] ' ||
                COALESCE(note, '')
           WHERE used = 0 AND (minutes IS NOT NULL OR edging = 1)"""
    )

    # Why: rows below the new watched threshold are exposures; only relapse events the daily-log flow generated go.
    await db.execute(
        """UPDATE feniks_daily
           SET note = '[legacy watched outcome below 5-minute contract: ' ||
                COALESCE(CAST(minutes AS TEXT) || ' min', 'minutes not recorded') ||
                CASE WHEN edging = 1 THEN '; edging yes' ELSE '' END || '] ' ||
                COALESCE(note, '')
           WHERE used = 1 AND COALESCE(minutes, 0) < 5"""
    )
    await db.execute(
        """DELETE FROM pmo_events
           WHERE event_type = 'relapse' AND notes = 'via daily log'
             AND date IN (SELECT date FROM feniks_daily WHERE used = 1 AND COALESCE(minutes, 0) < 5)"""
    )
    await db.execute(
        "UPDATE feniks_daily SET used = 0, minutes = NULL, edging = 0 WHERE used = 1 AND COALESCE(minutes, 0) < 5"
    )
    await db.execute("UPDATE feniks_daily SET minutes = NULL, edging = 0 WHERE used = 0")
