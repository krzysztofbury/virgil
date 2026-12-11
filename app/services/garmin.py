"""Connecting an account to Garmin: sign-in with an optional MFA step, the stored token bundle, disconnect.

The password lives only in the request that signs in. When Garmin asks for a
code, the pending sign-in (Garmin session cookies, no password) waits in this
process's memory for `PENDING_MFA_SECONDS`, never in a database, cookie, log or
job, and a restart simply asks the person to sign in again.

Garmin calls run on their own small thread pool of `GARMIN_WORKERS`, so a slow
or throttling Garmin never holds the default pool that password checks use.
Sign-in and code checks run one per account and at most `GARMIN_WORKERS` at
once; one that would wait for a worker is refused instead. `open_session`
takes no such slot and waits for a free worker.
"""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum

from app.services.encryption import decrypt, encrypt
from app.services.garmin_client import (
    GarminClient,
    GarminError,
    GarminRateLimited,
    GarminSession,
    GarminSignInRefused,
    GarminTokenRefused,
    LibraryGarminClient,
    NeedsMfa,
    SignedIn,
)
from app.services.garmin_schedule import clear_backoff

logger = logging.getLogger(__name__)

PROVIDER = "garmin"
PENDING_MFA_SECONDS = 5 * 60
MAX_PENDING_SIGN_INS = 200
MAX_CODE_ATTEMPTS = 3
SIGN_IN_LIMIT = 8
SIGN_IN_WINDOW_SECONDS = 15 * 60
GARMIN_WORKERS = 2

_executor = ThreadPoolExecutor(max_workers=GARMIN_WORKERS, thread_name_prefix="garmin")


def garmin_client() -> GarminClient:
    return LibraryGarminClient()


def _now() -> float:
    return time.monotonic()


class Outcome(StrEnum):
    CONNECTED = "connected"
    NEEDS_CODE = "needs_code"
    REFUSED = "refused"
    WRONG_CODE = "wrong_code"
    TOO_MANY_CODES = "too_many_codes"
    EXPIRED = "expired"
    THROTTLED = "throttled"
    LIMITED = "limited"
    UNAVAILABLE = "unavailable"
    BUSY = "busy"
    CANCELLED = "cancelled"


@dataclass
class _PendingSignIn:
    state: dict
    expires_at: float
    attempts_left: int
    expiry: asyncio.TimerHandle | None = field(default=None, repr=False)


_pending: dict[str, _PendingSignIn] = {}
_attempts: dict[str, list[float]] = {}
_in_flight: set[str] = set()
_generation: dict[str, int] = {}


def _drop_pending(user_id: str) -> None:
    pending = _pending.pop(user_id, None)
    if pending and pending.expiry:
        pending.expiry.cancel()


def _drop_expired(now: float) -> None:
    for user_id in [u for u, p in _pending.items() if p.expires_at <= now and u not in _in_flight]:
        _drop_pending(user_id)


def _expire(user_id: str, pending: _PendingSignIn) -> None:
    if _pending.get(user_id) is pending and user_id not in _in_flight:
        _drop_pending(user_id)


def has_pending_sign_in(user_id: str) -> bool:
    pending = _pending.get(user_id)
    return pending is not None and pending.expires_at > _now()


def forget_pending_sign_in(user_id: str) -> None:
    """Drop the account's code step and void any Garmin call still running for it."""
    _generation[user_id] = _generation.get(user_id, 0) + 1
    _drop_pending(user_id)


def _hold_pending(user_id: str, state: dict) -> None:
    now = _now()
    _drop_expired(now)
    _drop_pending(user_id)
    if len(_pending) >= MAX_PENDING_SIGN_INS:
        _drop_pending(min(_pending, key=lambda u: _pending[u].expires_at))
    pending = _PendingSignIn(state=state, expires_at=now + PENDING_MFA_SECONDS, attempts_left=MAX_CODE_ATTEMPTS)
    pending.expiry = asyncio.get_running_loop().call_later(PENDING_MFA_SECONDS, _expire, user_id, pending)
    _pending[user_id] = pending


def _busy(user_id: str) -> bool:
    return user_id in _in_flight or len(_in_flight) >= GARMIN_WORKERS


async def _on_garmin_thread(user_id: str, call, *args):
    """Run a blocking Garmin call on the Garmin pool, holding the account's in-flight slot until it ends."""
    _in_flight.add(user_id)
    try:
        return await asyncio.get_running_loop().run_in_executor(_executor, call, *args)
    finally:
        _in_flight.discard(user_id)


def _spend_attempt(user_id: str) -> bool:
    """Count one connect or code submission; False once the account used its window."""
    now = _now()
    recent = [t for t in _attempts.get(user_id, []) if t > now - SIGN_IN_WINDOW_SECONDS]
    if len(recent) >= SIGN_IN_LIMIT:
        _attempts[user_id] = recent
        return False
    recent.append(now)
    _attempts[user_id] = recent
    return True


async def _store_tokens(db, token_bundle: str) -> None:
    await db.execute(
        """INSERT INTO integrations (provider, client_id, client_secret_enc, access_token_enc, status)
        VALUES (?, '', '', ?, 'connected')
        ON CONFLICT(provider) DO UPDATE SET
            client_id = '', client_secret_enc = '', access_token_enc = excluded.access_token_enc,
            refresh_token_enc = '', token_expires_at = '', status = 'connected'""",
        (PROVIDER, encrypt(token_bundle)),
    )
    await db.commit()
    await clear_backoff(db)


def _failure(error: GarminError) -> Outcome:
    if isinstance(error, GarminRateLimited):
        return Outcome.THROTTLED
    return Outcome.UNAVAILABLE


async def start_sign_in(db, user_id: str, email: str, password: str) -> Outcome:
    if _busy(user_id):
        return Outcome.BUSY
    if not _spend_attempt(user_id):
        return Outcome.LIMITED
    forget_pending_sign_in(user_id)
    generation = _generation[user_id]
    try:
        result = await _on_garmin_thread(user_id, garmin_client().start_sign_in, email, password)
    except GarminSignInRefused:
        return Outcome.REFUSED
    except GarminError as error:
        logger.warning("Garmin sign-in failed: %s: %s", type(error).__name__, error)
        return _failure(error)
    if _generation[user_id] != generation:
        return Outcome.CANCELLED
    if isinstance(result, NeedsMfa):
        _hold_pending(user_id, result.pending_state)
        return Outcome.NEEDS_CODE
    await _store_tokens(db, result.token_bundle)
    return Outcome.CONNECTED


async def finish_sign_in(db, user_id: str, code: str) -> Outcome:
    if _busy(user_id):
        return Outcome.BUSY
    if not has_pending_sign_in(user_id):
        forget_pending_sign_in(user_id)
        return Outcome.EXPIRED
    if not _spend_attempt(user_id):
        return Outcome.LIMITED
    pending = _pending[user_id]
    generation = _generation.get(user_id, 0)
    try:
        result: SignedIn = await _on_garmin_thread(user_id, garmin_client().finish_sign_in, pending.state, code)
    except GarminSignInRefused:
        if _generation.get(user_id, 0) != generation:
            return Outcome.CANCELLED
        pending.attempts_left -= 1
        if pending.attempts_left <= 0:
            forget_pending_sign_in(user_id)
            return Outcome.TOO_MANY_CODES
        if not has_pending_sign_in(user_id):
            forget_pending_sign_in(user_id)
            return Outcome.EXPIRED
        return Outcome.WRONG_CODE
    except GarminError as error:
        logger.warning("Garmin code check failed: %s: %s", type(error).__name__, error)
        _drop_expired(_now())
        return _failure(error)
    if _generation.get(user_id, 0) != generation:
        return Outcome.CANCELLED
    forget_pending_sign_in(user_id)
    await _store_tokens(db, result.token_bundle)
    return Outcome.CONNECTED


async def disconnect(db, user_id: str) -> bool:
    """Delete the stored token bundle. Data synced from Garmin stays."""
    forget_pending_sign_in(user_id)
    cursor = await db.execute("DELETE FROM integrations WHERE provider = ?", (PROVIDER,))
    await db.commit()
    await clear_backoff(db)
    return cursor.rowcount == 1


@dataclass(frozen=True)
class OpenedSession:
    """A session and the encrypted bundle stored for it, to tell whether the account connected again since."""

    session: GarminSession
    token_enc: str


async def open_session(db) -> OpenedSession | None:
    """A session from the stored tokens, or None when there are none, Garmin refused them, or they were replaced.

    A refusal sets the integration to `error`, which shows the reconnect prompt.
    A refreshed bundle is stored only over the tokens the session was opened
    from, so a reconnect made while it opened keeps its own tokens.
    `GarminRateLimited` and `GarminUnavailable` reach the caller and change nothing.
    """
    stored_enc = await connected_tokens(db)
    if stored_enc is None:
        return None
    stored = decrypt(stored_enc)
    try:
        session = await on_garmin_pool(garmin_client().open_session, stored)
    except GarminTokenRefused:
        await mark_needs_reconnect(db, stored_enc)
        return None
    if session.token_bundle != stored:
        refreshed_enc = encrypt(session.token_bundle)
        cursor = await db.execute(
            "UPDATE integrations SET access_token_enc = ? WHERE provider = ? AND access_token_enc = ?",
            (refreshed_enc, PROVIDER, stored_enc),
        )
        await db.commit()
        if cursor.rowcount != 1:
            return None
        stored_enc = refreshed_enc
    return OpenedSession(session, stored_enc)


async def on_garmin_pool(call, *args):
    """Run a blocking Garmin call on the Garmin pool, waiting for a free worker."""
    return await asyncio.get_running_loop().run_in_executor(_executor, call, *args)


async def mark_needs_reconnect(db, token_enc: str) -> None:
    """Garmin refused `token_enc`: stop syncing and show the reconnect prompt, unless the account connected again."""
    logger.warning("Garmin refused the stored tokens; the integration needs reconnecting")
    await db.execute(
        "UPDATE integrations SET status = 'error' WHERE provider = ? AND access_token_enc = ?", (PROVIDER, token_enc)
    )
    await db.commit()


async def connected_tokens(db) -> str | None:
    """The encrypted token bundle of a connected Garmin integration, or None."""
    rows = await db.execute_fetchall(
        "SELECT access_token_enc FROM integrations WHERE provider = ? AND status = 'connected'", (PROVIDER,)
    )
    return rows[0]["access_token_enc"] if rows and rows[0]["access_token_enc"] else None
