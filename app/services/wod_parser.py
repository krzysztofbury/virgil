"""Parse a free-text WOD note into structured training entries.

The user writes one messy line from memory after training; an LLM turns it into
entries. The model is constrained to the movement vocabulary held in
exercise_library — every non-archived row, not just the ones labelled
'CrossFit' — without a closed list it invents 'Thruster', 'thrusters' and
'Thruster 43kg' as three movements and the catalogue rots within a month.

Anything the model returns outside that vocabulary is reported as unmatched
rather than created, so the user resolves it on the confirmation screen. So is
an entry for a listed movement the note never writes by its name or an alias,
and equipment survives only where the note states it (#187): the first live
evaluation found smaller models doing both, against the prompt.
"""

import logging
import re
from dataclasses import dataclass, field

from app.services.llm import call_llm, parse_andy_response
from app.services.movement_vocab import EQUIPMENT

logger = logging.getLogger(__name__)

MAX_WOD_CHARS = 4000

# Why: see docs/adr/0026-wod-parser-bounds.md
MAX_LIBRARY_MOVEMENTS = 500

# Why: see docs/adr/0026-wod-parser-bounds.md
MAX_PARSED_ENTRIES = 200

_SYSTEM_PROMPT = """You extract structured training data from a short, messy \
note a CrossFit athlete wrote from memory after a session. The note may be in \
Polish or English and may mix both.

Return ONLY a JSON object of this exact shape:
{"entries": [{"movement": str, "set_number": int, "reps": int|null,
 "weight": float|null, "duration": float|null, "equipment": str|null, "note": str}], "unmatched": [str]}

Rules:
- "movement" MUST be copied verbatim from the allowed movement list below. \
Never invent a movement name and never translate one.
- A list line may show spellings after "also written:". A note using one of \
them means that movement; still return the list name, never the spelling.
- Any movement in the note that is not in the list goes into "unmatched" as the \
user wrote it. Do not guess a near match.
- "equipment" is one of: barbell, dumbbell, kettlebell, plate, bodyweight, ball, \
band, machine, other - only when the note says it (DB = dumbbell, KB = \
kettlebell); otherwise null. "dumbbell hang snatch" is Hang Snatch with \
equipment dumbbell.
- Rep schemes such as "21-15-9" produce one entry per round, set_number 1,2,3, \
with reps 21, 15, 9 and the scheme copied into "note".
- "5x5 @70" produces 5 entries, set_number 1..5, reps 5, weight 70.
- "weight" is kilograms. "duration" is seconds.
- A metcon result (a finishing time, or rounds+reps for an AMRAP) goes into the \
"note" of that movement's first entry. Do not invent an entry for it.
- Omit nothing you can map; guess nothing you cannot.

Allowed movements:
"""


# Why: smaller models fill in equipment from the movement name, so it survives only when its word is in the note (#187).
EQUIPMENT_WORDS = (
    (re.compile(r"\b(?:barbells?|sztang\w*)\b", re.IGNORECASE), "barbell"),
    (re.compile(r"\b(?:dumbbells?|db|hantl\w*)\b", re.IGNORECASE), "dumbbell"),
    (re.compile(r"\b(?:kettlebells?|kb|odważnik\w*)\b", re.IGNORECASE), "kettlebell"),
    (re.compile(r"\b(?:plates?|talerz\w*)\b", re.IGNORECASE), "plate"),
    (re.compile(r"\b(?:bodyweight|body weight)\b", re.IGNORECASE), "bodyweight"),
    (re.compile(r"\b(?:balls?|piłk\w*)\b", re.IGNORECASE), "ball"),
    (re.compile(r"\b(?:bands?|gum\w*)\b", re.IGNORECASE), "band"),
    (re.compile(r"\b(?:machines?|maszyn\w*)\b", re.IGNORECASE), "machine"),
)

# Why: an apostrophe inside a word ("farmer's") keeps it one word.
_WORD = re.compile(r"\w+(?:['’]\w+)*")


def _words(text: str) -> list[tuple[str, int, int]]:
    return [(m.group().lower().replace("'", "").replace("’", ""), m.start(), m.end()) for m in _WORD.finditer(text)]


# Why: English endings and the Polish ones a gym word takes ("pull-upy", "OHS-ów").
_SHORT_ENDINGS = ("", "s", "es", "ing", "ed", "y", "i", "a", "e", "u", "ów", "om", "em", "ach", "ami")


def _same_word(written: str, listed: str) -> bool:
    """A written word for a listed one: the same word, or the listed word plus
    one allowed ending (_SHORT_ENDINGS).

    Any other extra letters make another word: "DU" does not match "dumbbell",
    "Run" does not match "rundy", "Back" does not match "backpack" and "Clean"
    does not match "cleaner" (#238).
    """
    return any(written == listed + ending for ending in _SHORT_ENDINGS)


_SET_COUNTING_PLURALS = frozenset({"rows"})


def _joiners(gap: str) -> set[str]:
    return {char for char in gap if char in "/+"}


def _gaps(text: str, words: list[tuple[str, int, int]]) -> list[set[str]]:
    return [_joiners(text[before[2] : after[1]]) for before, after in zip(words, words[1:], strict=False)]


def _occurrences(term: str, note_words: list[tuple[str, int, int]], text: str) -> list[tuple[int, int]]:
    """Where the note (`text`, split into `note_words`) writes `term`, as character spans.

    The term's words must appear in order, each as the same word (_same_word),
    or run together ("pullups" for Pull-up). A misspelling ("pul ups") or another
    word ("bieg" for Run) does not match. A plural that counts sets ("3 rows of
    10 burpees") matches a one-word term only when the term spells it (#250).
    A "/" or "+" between two note words joins two movements, so the term spans
    it only where the term writes the same separator, or "&" for a "+" ("clean +
    jerk" is Clean & Jerk) (#294).
    """
    term_words = _words(term)
    parts = [word for word, _, _ in term_words]
    if not parts:
        return []
    term_gaps = _gaps(term.replace("&", "+"), term_words)
    joined = "".join(parts)
    spans = []
    for i, (word, start, end) in enumerate(note_words):
        if len(parts) == 1 and word in _SET_COUNTING_PLURALS and word != parts[0]:
            continue
        if len(parts) > 1 and _same_word(word, joined):
            spans.append((start, end))
        window = note_words[i : i + len(parts)]
        if (
            len(window) == len(parts)
            and all(_same_word(w, p) for (w, _, _), p in zip(window, parts, strict=True))
            and all(gap <= allowed for gap, allowed in zip(_gaps(text, window), term_gaps, strict=True))
        ):
            spans.append((start, window[-1][2]))
    return spans


def _longest_written(spans_by_name: dict[str, list[tuple[int, int]]]) -> dict[str, list[tuple[int, int]]]:
    """Each movement's spans that no longer listed movement covers.

    "bench press" is Bench Press, not also the Overhead Press alias "press";
    "power clean" is not also Clean (#250).
    """
    every = [(start, end) for spans in spans_by_name.values() for start, end in spans]

    def covered(start: int, end: int) -> bool:
        return any(s <= start and end <= e and e - s > end - start for s, e in every)

    kept = {name: [span for span in spans if not covered(*span)] for name, spans in spans_by_name.items()}
    return {name: spans for name, spans in kept.items() if spans}


# Why: a note lists its parts on lines or between commas and semicolons.
_PART = re.compile(r"[^,;\n]+")


def _unwritten_parts(text: str, written: list[tuple[int, int]], reported: list[str]) -> list[str]:
    """The parts of the note that write no listed movement and that the model
    did not report itself: where a refused entry's movement was written."""
    reported_lower = [name.lower() for name in reported]
    parts = []
    for m in _PART.finditer(text):
        part = m.group().strip(" \t:.-")
        if not _WORD.search(part) or any(m.start() < end and start < m.end() for start, end in written):
            continue
        if any(name in part.lower() or part.lower() in name for name in reported_lower):
            continue
        parts.append(part)
    return parts


def _equipment_in(text: str, offset: int = 0) -> list[tuple[int, str]]:
    return sorted((m.start() + offset, value) for pattern, value in EQUIPMENT_WORDS for m in pattern.finditer(text))


@dataclass(frozen=True)
class ParsedEntry:
    movement: str
    set_number: int
    reps: int | None
    weight: float | None
    duration: float | None
    note: str
    equipment: str | None = None


@dataclass(frozen=True)
class ParsedWod:
    entries: list[ParsedEntry] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    # Why: see docs/adr/0026-wod-parser-bounds.md
    dropped: int = 0


async def canonical_movements(db) -> list[dict]:
    """The closed vocabulary: every active exercise_library row, deduped by name.

    Tags organise the Settings picker; they do not gate what the parser may
    recognise. exercise_library as a whole — Warmup, Stretching, Gym
    classics, Kettlebell, ... not just CrossFit — is the user's curated
    dictionary, and a warm-up or a barbell lift the user actually logs
    deserves the same closed-vocabulary treatment a CrossFit movement gets.

    exercise_library.name is UNIQUE(name COLLATE NOCASE) (migration 019), but
    that constraint — like SQLite's lower() it's built on — only folds ASCII
    case: 'ĆWICZENIE' and 'ćwiczenie' both satisfy it as distinct rows (SQL
    lower('ĆWICZENIE') is 'Ćwiczenie' — only the ASCII letters fold; the
    leading Ć does not). validate_library_write's own dup checks close that
    gap by comparing in Python (str.lower(), fully Unicode-aware) instead of
    delegating to SQL, so a write through either surface is refused before
    any duplicate — ASCII or not — reaches the table. It used to be possible
    for a name to exist twice under two categories (Back Squat, Bench Press,
    Deadlift and Pull-up all did, briefly, before migration 019 merged them);
    that is no longer reachable through the app, but the
    dedupe-by-first-seen-name below stays as defense in depth against a
    hand-edited or otherwise malformed database: display_order alone is the
    tie-break, should a duplicate ever appear. This function is the one place
    that needs it: the SELECT above has no WHERE on name, so two rows that
    differ only in a non-ASCII letter's case both come back from the same
    query and must be collapsed here. resolve_movement() in wod_movements.py
    no longer carries the equivalent machinery — its WHERE targets one
    specific name, and lower(name) = lower(?) compares both sides with the
    same SQL lower() this table's UNIQUE constraint is built on, so two rows
    that both matched would, by transitivity, also match each other and would
    already violate that constraint. There is nothing for it to break a tie
    among. The two functions still agree on which row wins: whatever name
    this function surfaces for a movement is the exact string
    resolve_movement() is later called with, and a query for an exact name
    can only ever match the row that owns it.
    """
    rows = await db.execute_fetchall(
        "SELECT name, section, metric FROM exercise_library WHERE archived = 0 ORDER BY display_order"
    )
    seen: set[str] = set()
    movements: list[dict] = []
    for r in rows:
        row = dict(r)
        key = row["name"].lower()
        if key in seen:
            continue
        seen.add(key)
        movements.append(row)

    aliases = await db.execute_fetchall(
        "SELECT a.alias, l.name FROM exercise_aliases a JOIN exercise_library l ON l.id = a.library_id "
        "WHERE l.archived = 0 ORDER BY a.alias"
    )
    by_name: dict[str, list[str]] = {}
    for alias, name in aliases:
        by_name.setdefault(name.lower(), []).append(alias)
    for movement in movements:
        movement["aliases"] = by_name.get(movement["name"].lower(), [])

    assert len(movements) <= MAX_LIBRARY_MOVEMENTS, (
        f"movement vocabulary has grown to {len(movements)} rows "
        f"(max {MAX_LIBRARY_MOVEMENTS}) — prune exercise_library before the WOD "
        "parser's system prompt grows any further"
    )
    return movements


def _entry_equipment(model_value, spans: list[tuple[int, int]], text: str, free: set[str]) -> str | None:
    """The equipment the note states for this entry.

    The word in the movement as written wins ("KB swings" is kettlebell whatever
    the model said, and "Barbell Row" is barbell when the model forgot it). Else
    the model's value stands only when a free equipment word in the note says it.
    """
    for start, end in spans:
        named = _equipment_in(text[start:end], start)
        if named:
            return named[0][1]
    return model_value if model_value in EQUIPMENT and model_value in free else None


def _coerce(value, caster):
    if value is None:
        return None
    try:
        return caster(value)
    except TypeError, ValueError:
        raise


async def parse_wod(db, text: str) -> ParsedWod:
    """Turn a free-text WOD note into entries constrained to the library."""
    if not text or not text.strip():
        raise ValueError("WOD text is empty")

    text = text.strip()[:MAX_WOD_CHARS]
    movements = await canonical_movements(db)
    by_lower = {alias.lower(): m["name"] for m in movements for alias in m["aliases"]}
    by_lower.update({m["name"].lower(): m["name"] for m in movements})

    system_prompt = _SYSTEM_PROMPT + "\n".join(
        f"- {m['name']}" + (f" (also written: {', '.join(m['aliases'])})" if m["aliases"] else "") for m in movements
    )
    # Why: see docs/adr/0027-wod-parse-token-cap.md
    raw = await call_llm(db, system_prompt, text, json_mode=True, max_tokens=16384)
    payload = parse_andy_response(raw)

    raw_entries = payload.get("entries")
    raw_unmatched = payload.get("unmatched")
    entries: list[ParsedEntry] = []
    unmatched: list[str] = [str(u) for u in raw_unmatched] if isinstance(raw_unmatched, list) else []

    # Why: smaller models map an unlisted name onto a listed movement, hiding the gap `unmatched` shows, so unwritten ones are refused (#187).
    note_parts = [[(w, s + p.start(), e + p.start()) for w, s, e in _words(p.group())] for p in _PART.finditer(text)]
    written = _longest_written(
        {
            m["name"]: [
                span
                for term in [m["name"], *m["aliases"]]
                for words in note_parts
                for span in _occurrences(term, words, text)
            ]
            for m in movements
        }
    )
    items = raw_entries if isinstance(raw_entries, list) else []
    returned = {
        by_lower.get(str(item.get("movement") or "").strip().lower()) for item in items if isinstance(item, dict)
    }
    # Why: an equipment word inside a returned movement as written ("KB swings") belongs to it; the note's other ones are free.
    claimed = [span for name in returned if name in written for span in written[name]]
    free_equipment = {
        value for at, value in _equipment_in(text) if not any(start <= at < end for start, end in claimed)
    }
    # Why: a refused entry is reported by what the note wrote for it while an unclaimed part is left, then by its name.
    unwritten = _unwritten_parts(text, [span for spans in written.values() for span in spans], unmatched)

    refused: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            # Why: nothing identifiable to surface in `unmatched`, so the container log is where it shows.
            logger.warning("WOD parser skipped a non-object entry: %r", item)
            continue
        name = str(item.get("movement") or "").strip()
        canonical = by_lower.get(name.lower())
        if not canonical:
            if name and name not in unmatched:
                unmatched.append(name)
            continue
        if canonical not in written:
            if canonical not in refused:
                refused.add(canonical)
                logger.warning("WOD parser refused %r: the note writes no listed name or alias for it", canonical)
                label = unwritten.pop(0) if unwritten else canonical
                if label not in unmatched:
                    unmatched.append(label)
            continue
        try:
            # Why: a set below 1 is model nonsense; silently merging set 0 into set 1 corrupts the workout, the failure that hides longest.
            parsed_set = _coerce(item.get("set_number"), int)
            if parsed_set is None:
                parsed_set = 1
            elif parsed_set < 1:
                logger.warning("WOD parser clamped set_number %r to 1 for %r", parsed_set, canonical)
                parsed_set = 1
            entry = ParsedEntry(
                movement=canonical,
                set_number=parsed_set,
                reps=_coerce(item.get("reps"), int),
                weight=_coerce(item.get("weight"), float),
                duration=_coerce(item.get("duration"), float),
                note=str(item.get("note") or "")[:200],
                equipment=_entry_equipment(item.get("equipment"), written[canonical], text, free_equipment),
            )
        except TypeError, ValueError:
            # Why: a malformed row ("21-15-9" reps, "43kg") must not vanish from the confirm screen, so it shows as unmatched.
            logger.warning("WOD parser could not coerce entry for %r: %r", canonical, item)
            if canonical not in unmatched:
                unmatched.append(canonical)
            continue
        entries.append(entry)

    # Why: see docs/adr/0026-wod-parser-bounds.md
    dropped = 0
    if len(unmatched) > MAX_PARSED_ENTRIES:
        dropped += len(unmatched) - MAX_PARSED_ENTRIES
        unmatched = unmatched[:MAX_PARSED_ENTRIES]
    room = MAX_PARSED_ENTRIES - len(unmatched)
    if len(entries) > room:
        dropped += len(entries) - room
        entries = entries[:room]
    if dropped:
        logger.warning("WOD parser truncated %s rows past the confirm limit of %s", dropped, MAX_PARSED_ENTRIES)

    assert len(entries) + len(unmatched) <= MAX_PARSED_ENTRIES, (
        f"parser returned {len(entries) + len(unmatched)} confirm rows, above {MAX_PARSED_ENTRIES}"
    )
    return ParsedWod(entries=entries, unmatched=unmatched, dropped=dropped)
