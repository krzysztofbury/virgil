"""Connecting Garmin from Settings > Connections: sign-in, the MFA step, disconnect and a refused token.

Garmin itself is replaced by `FakeGarmin` at the adapter boundary
(`app.services.garmin.garmin_client`); the adapter's own translation of the
library's errors is covered at the end against the installed `garminconnect`.
"""

import asyncio
import logging
import os
import sqlite3
import threading
from pathlib import Path

import aiosqlite
import pytest

import app.services.garmin as garmin
from app.services.encryption import decrypt, encrypt
from app.services.garmin_client import (
    GarminRateLimited,
    GarminSession,
    GarminSignInRefused,
    GarminTokenRefused,
    GarminUnavailable,
    NeedsMfa,
    SignedIn,
)
from tests.helpers import csrf_token, user_db_path

PASSWORD = "Synthetic-Garmin-Pa55word-7Q"  # pragma: allowlist secret - synthetic fixture
BUNDLE = '{"di_token": "synthetic-di-token-41", "di_refresh_token": "synthetic-refresh-41", "di_client_id": "x"}'
PENDING = {"flow": "portal", "cookies": [{"name": "SESSION", "value": "synthetic-sso-cookie-9"}]}
TAB = "/settings?tab=integrations"


class FakeGarmin:
    """What the adapter returns, per the `garminconnect` 0.3.22 contract read in api/base.py and client/sso.py."""

    def __init__(self, *, needs_mfa=False, sign_in_error=None, code="123456", mfa_error=None, session_error=None):
        self.needs_mfa = needs_mfa
        self.sign_in_error = sign_in_error
        self.code = code
        self.mfa_error = mfa_error
        self.session_error = session_error
        self.refreshed_bundle = BUNDLE
        self.calls: list[tuple] = []
        self.ran_on_event_loop = False
        self.threads: set[str] = set()
        self.hold: threading.Event | None = None
        self.entered = threading.Event()

    def _note(self, *call):
        self.calls.append(call)
        self.threads.add(threading.current_thread().name)
        try:
            asyncio.get_running_loop()
            self.ran_on_event_loop = True
        except RuntimeError:
            pass
        if self.hold:
            self.entered.set()
            assert self.hold.wait(5), "the test never released the Garmin call"

    def start_sign_in(self, email, password):
        self._note("start", email, password)
        if self.sign_in_error:
            raise self.sign_in_error
        return NeedsMfa(pending_state=PENDING) if self.needs_mfa else SignedIn(token_bundle=BUNDLE)

    def finish_sign_in(self, pending_state, code):
        self._note("finish", pending_state, code)
        if self.mfa_error:
            raise self.mfa_error
        if code != self.code:
            raise GarminSignInRefused("code")
        return SignedIn(token_bundle=BUNDLE)

    def open_session(self, token_bundle):
        self._note("open", token_bundle)
        if self.session_error:
            raise self.session_error
        return GarminSession(api=object(), token_bundle=self.refreshed_bundle)


def _clear_sign_in_state():
    for user_id in list(garmin._pending):
        garmin._drop_pending(user_id)
    garmin._attempts.clear()
    garmin._in_flight.clear()
    garmin._generation.clear()


@pytest.fixture(autouse=True)
def _fresh_sign_in_state():
    _clear_sign_in_state()
    yield
    _clear_sign_in_state()


@pytest.fixture
def fake(monkeypatch):
    stub = FakeGarmin()
    monkeypatch.setattr(garmin, "garmin_client", lambda: stub)
    return stub


def _post(client, path, data=None):
    token = csrf_token(client, TAB)
    return client.post(path, data={"_csrf_token": token, **(data or {})}, follow_redirects=False)


def _connect(client, password=PASSWORD):
    return _post(client, "/settings/garmin/connect", {"email": "runner@example.com", "password": password})


def _garmin_row() -> dict | None:
    with sqlite3.connect(user_db_path()) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM integrations WHERE provider = 'garmin'").fetchone()
    return dict(row) if row else None


def _garmin_card(client) -> str:
    page = client.get(TAB).text
    start = page.index('id="garmin"')
    return page[start : page.index("</section>", start)]


def test_sign_in_without_mfa_stores_the_bundle_encrypted(auth_client, fake):
    response = _connect(auth_client)

    assert response.status_code == 303
    assert "msg=Garmin+connected" in response.headers["location"]
    row = _garmin_row()
    assert row["status"] == "connected"
    assert (row["client_id"], row["client_secret_enc"], row["refresh_token_enc"]) == ("", "", "")
    assert row["access_token_enc"] != BUNDLE
    assert decrypt(row["access_token_enc"]) == BUNDLE
    assert fake.calls == [("start", "runner@example.com", PASSWORD)]
    assert not fake.ran_on_event_loop
    assert all(name.startswith("garmin") for name in fake.threads), fake.threads
    card = _garmin_card(auth_client)
    assert "Beta" in card
    assert "Connected" in card
    assert "/settings/garmin/disconnect" in card


def test_sign_in_with_mfa_asks_for_the_code_then_connects(auth_client, fake):
    fake.needs_mfa = True

    started = _connect(auth_client)

    assert "msg=Garmin+sent+you+a+sign-in+code" in started.headers["location"]
    assert _garmin_row() is None
    card = _garmin_card(auth_client)
    assert 'name="code"' in card
    assert 'autocomplete="one-time-code"' in card
    assert 'name="password"' not in card

    finished = _post(auth_client, "/settings/garmin/mfa", {"code": " 123 456 "})

    assert "msg=Garmin+connected" in finished.headers["location"]
    assert fake.calls[-1] == ("finish", PENDING, "123456")
    assert not fake.ran_on_event_loop
    assert decrypt(_garmin_row()["access_token_enc"]) == BUNDLE
    assert garmin._pending == {}
    assert 'name="code"' not in _garmin_card(auth_client)


def test_a_wrong_code_keeps_the_step_until_the_attempts_run_out(auth_client, fake):
    fake.needs_mfa = True
    _connect(auth_client)

    for attempt in range(1, garmin.MAX_CODE_ATTEMPTS):
        wrong = _post(auth_client, "/settings/garmin/mfa", {"code": "000000"})
        assert "err=Garmin+did+not+accept+that+code" in wrong.headers["location"], attempt
        assert 'name="code"' in _garmin_card(auth_client)

    last = _post(auth_client, "/settings/garmin/mfa", {"code": "000000"})

    assert "err=Too+many+wrong+codes" in last.headers["location"]
    assert garmin._pending == {}
    assert _garmin_row() is None
    assert 'name="password"' in _garmin_card(auth_client)


def test_an_expired_pending_sign_in_is_not_sent_to_garmin(auth_client, fake, monkeypatch):
    fake.needs_mfa = True
    clock = [1000.0]
    monkeypatch.setattr(garmin, "_now", lambda: clock[0])
    _connect(auth_client)
    clock[0] += garmin.PENDING_MFA_SECONDS - 1
    assert 'name="code"' in _garmin_card(auth_client)

    clock[0] += 1
    response = _post(auth_client, "/settings/garmin/mfa", {"code": "123456"})

    assert "err=That+Garmin+sign-in+expired" in response.headers["location"]
    assert [call[0] for call in fake.calls] == ["start"]
    assert garmin._pending == {}
    assert _garmin_row() is None


@pytest.mark.parametrize("code", ["", "   ", "12a456", "12", "１２３４５６"])
def test_a_malformed_code_is_not_sent_to_garmin(auth_client, fake, code):
    fake.needs_mfa = True
    _connect(auth_client)

    response = _post(auth_client, "/settings/garmin/mfa", {"code": code})

    assert "err=Enter+the+code+from+Garmin" in response.headers["location"]
    assert [call[0] for call in fake.calls] == ["start"]
    assert 'name="code"' in _garmin_card(auth_client)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (GarminSignInRefused("x"), "err=Garmin+did+not+accept+that+email+and+password"),
        (GarminRateLimited("x"), "err=Garmin+is+limiting+sign-ins"),
        (GarminUnavailable("x"), "err=Garmin+could+not+be+reached"),
    ],
    ids=["refused", "throttled", "unreachable"],
)
def test_a_failed_sign_in_stores_nothing(auth_client, fake, error, message):
    fake.sign_in_error = error

    response = _connect(auth_client)

    assert message in response.headers["location"]
    assert _garmin_row() is None


def test_disconnect_deletes_only_the_garmin_tokens(auth_client, fake):
    with sqlite3.connect(user_db_path()) as db:
        db.execute(
            "INSERT INTO integrations (provider, client_id, client_secret_enc, access_token_enc, status) "
            "VALUES ('oura', 'oura-client', ?, ?, 'connected')",
            (encrypt("oura-secret"), encrypt("oura-access")),
        )
        db.execute(
            "INSERT INTO wearable_daily (date, source, sleep_score) "
            "VALUES ('2026-12-01', 'oura', 81), ('2026-12-01', 'garmin', 77)"
        )
    _connect(auth_client)

    response = _post(auth_client, "/settings/garmin/disconnect")

    assert "msg=Garmin+disconnected" in response.headers["location"]
    assert _garmin_row() is None
    with sqlite3.connect(user_db_path()) as db:
        assert db.execute("SELECT status FROM integrations WHERE provider = 'oura'").fetchone() == ("connected",)
        kept = db.execute("SELECT source, sleep_score FROM wearable_daily ORDER BY source").fetchall()
        assert kept == [("garmin", 77), ("oura", 81)]
    assert 'name="password"' in _garmin_card(auth_client)
    again = _post(auth_client, "/settings/garmin/disconnect")
    assert "err=Garmin+is+not+connected" in again.headers["location"]


async def _open_session_on_user_db():
    db = await aiosqlite.connect(user_db_path())
    db.row_factory = aiosqlite.Row
    try:
        return await garmin.open_session(db)
    finally:
        await db.close()


def test_a_refused_token_asks_for_a_reconnect(auth_client, fake):
    _connect(auth_client)
    fake.session_error = GarminTokenRefused("x")

    assert asyncio.run(_open_session_on_user_db()) is None

    assert _garmin_row()["status"] == "error"
    card = _garmin_card(auth_client)
    assert "Reconnect needed" in card
    assert "Garmin stopped accepting the connection. Connect again to keep syncing." in card
    assert 'name="password"' in card
    fake.session_error = None
    assert asyncio.run(_open_session_on_user_db()) is None, "an integration waiting for a reconnect opens no session"

    _connect(auth_client)
    assert _garmin_row()["status"] == "connected"


@pytest.mark.parametrize("error", [GarminRateLimited("x"), GarminUnavailable("x")], ids=["throttled", "unreachable"])
def test_a_transient_failure_keeps_the_connection(auth_client, fake, error):
    _connect(auth_client)
    fake.session_error = error

    with pytest.raises(type(error)):
        asyncio.run(_open_session_on_user_db())

    assert _garmin_row()["status"] == "connected"


def test_a_refreshed_bundle_replaces_the_stored_one(auth_client, fake):
    _connect(auth_client)
    fake.refreshed_bundle = BUNDLE.replace("41", "42")

    opened = asyncio.run(_open_session_on_user_db())

    assert opened.session.token_bundle == fake.refreshed_bundle
    assert decrypt(_garmin_row()["access_token_enc"]) == fake.refreshed_bundle
    assert not fake.ran_on_event_loop
    assert [call[0] for call in fake.calls] == ["start", "open"]
    assert all(name.startswith("garmin") for name in fake.threads), fake.threads


def test_sign_in_submissions_are_limited_per_account(auth_client, fake):
    fake.sign_in_error = GarminSignInRefused("x")
    for _ in range(garmin.SIGN_IN_LIMIT):
        assert "err=Garmin+did+not+accept" in _connect(auth_client).headers["location"]

    blocked = _connect(auth_client)

    assert "err=Too+many+Garmin+sign-in+attempts" in blocked.headers["location"]
    assert len(fake.calls) == garmin.SIGN_IN_LIMIT


def test_code_submissions_spend_the_same_budget(fake, monkeypatch):
    fake.needs_mfa = True
    fake.mfa_error = GarminRateLimited("x")

    async def scenario():
        outcomes = [await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)]
        for _ in range(garmin.SIGN_IN_LIMIT):
            outcomes.append(await garmin.finish_sign_in(None, "account-a", "123456"))
        outcomes.append(await garmin.start_sign_in(None, "account-b", "b@example.com", PASSWORD))
        return outcomes

    outcomes = asyncio.run(scenario())

    assert outcomes[0] == garmin.Outcome.NEEDS_CODE
    assert outcomes[1 : garmin.SIGN_IN_LIMIT] == [garmin.Outcome.THROTTLED] * (garmin.SIGN_IN_LIMIT - 1)
    assert outcomes[garmin.SIGN_IN_LIMIT] == garmin.Outcome.LIMITED
    assert outcomes[-1] == garmin.Outcome.NEEDS_CODE, "another account keeps its own budget"


def test_the_window_frees_attempts_after_it_passes(fake, monkeypatch):
    fake.sign_in_error = GarminSignInRefused("x")
    clock = [0.0]
    monkeypatch.setattr(garmin, "_now", lambda: clock[0])

    async def attempt():
        return await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)

    for _ in range(garmin.SIGN_IN_LIMIT):
        asyncio.run(attempt())
    assert asyncio.run(attempt()) == garmin.Outcome.LIMITED
    fifteen_minutes = 15 * 60
    clock[0] += fifteen_minutes - 1
    assert asyncio.run(attempt()) == garmin.Outcome.LIMITED, "the message promises 15 minutes"
    clock[0] += 1

    assert asyncio.run(attempt()) == garmin.Outcome.REFUSED


def test_pending_sign_ins_are_bounded(fake, monkeypatch):
    fake.needs_mfa = True
    monkeypatch.setattr(garmin, "MAX_PENDING_SIGN_INS", 3)

    async def scenario():
        for n in range(5):
            await garmin.start_sign_in(None, f"account-{n}", "a@example.com", PASSWORD)

    asyncio.run(scenario())

    assert sorted(garmin._pending) == ["account-2", "account-3", "account-4"]


def test_cancel_forgets_the_code_step(auth_client, fake):
    fake.needs_mfa = True
    _connect(auth_client)

    response = _post(auth_client, "/settings/garmin/mfa/cancel")

    assert "msg=Garmin+sign-in+cancelled" in response.headers["location"]
    assert garmin._pending == {}
    assert 'name="password"' in _garmin_card(auth_client)
    late = _post(auth_client, "/settings/garmin/mfa", {"code": "123456"})
    assert "err=That+Garmin+sign-in+expired" in late.headers["location"]
    assert [call[0] for call in fake.calls] == ["start"]


def test_disconnect_forgets_a_pending_code_step(auth_client, fake):
    _connect(auth_client)
    fake.needs_mfa = True
    _connect(auth_client)
    assert 'name="code"' in _garmin_card(auth_client)

    _post(auth_client, "/settings/garmin/disconnect")

    assert garmin._pending == {}
    assert _garmin_row() is None
    assert 'name="password"' in _garmin_card(auth_client)


def test_an_abandoned_code_step_is_dropped_when_it_expires(fake, monkeypatch):
    fake.needs_mfa = True
    monkeypatch.setattr(garmin, "PENDING_MFA_SECONDS", 0.05)

    async def scenario():
        await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)
        held = dict(garmin._pending)
        await asyncio.sleep(0.2)
        return held

    held = asyncio.run(scenario())

    assert list(held) == ["account-a"]
    assert garmin._pending == {}, "the Garmin cookies stay in memory after the code step expired"


async def _while_garmin_answers(fake, first, *others):
    """Start `first`, wait until it is inside Garmin, run `others` in turn, then let Garmin answer."""
    fake.hold = threading.Event()
    running = asyncio.create_task(first)
    try:
        assert await asyncio.to_thread(fake.entered.wait, 5)
        during = [await other for other in others]
    finally:
        fake.hold.set()
    return await running, during


def test_one_garmin_call_per_account_and_a_server_wide_cap(fake, monkeypatch):
    fake.sign_in_error = GarminSignInRefused("x")
    monkeypatch.setattr(garmin, "GARMIN_WORKERS", 2)

    async def scenario():
        fake.hold = threading.Event()
        first = asyncio.create_task(garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD))
        assert await asyncio.to_thread(fake.entered.wait, 5)
        fake.entered.clear()
        second = asyncio.create_task(garmin.start_sign_in(None, "account-b", "b@example.com", PASSWORD))
        assert await asyncio.to_thread(fake.entered.wait, 5)
        try:
            during = [
                await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD),
                await garmin.start_sign_in(None, "account-c", "c@example.com", PASSWORD),
            ]
        finally:
            fake.hold.set()
        return [await first, await second], during

    finished, during = asyncio.run(scenario())

    assert during == [garmin.Outcome.BUSY, garmin.Outcome.BUSY]
    assert finished == [garmin.Outcome.REFUSED, garmin.Outcome.REFUSED]
    assert len(fake.calls) == 2, "a refused sign-in never waits for a worker"
    assert sorted(garmin._attempts) == ["account-a", "account-b"], "a busy refusal spends no attempt"
    assert garmin._in_flight == set()


def test_parallel_codes_reach_garmin_one_at_a_time(fake):
    fake.needs_mfa = True

    async def scenario():
        await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)
        return await _while_garmin_answers(
            fake,
            garmin.finish_sign_in(None, "account-a", "000000"),
            garmin.finish_sign_in(None, "account-a", "000001"),
        )

    first, during = asyncio.run(scenario())

    assert first == garmin.Outcome.WRONG_CODE
    assert during == [garmin.Outcome.BUSY]
    assert [call[0] for call in fake.calls] == ["start", "finish"]
    assert garmin._pending["account-a"].attempts_left == garmin.MAX_CODE_ATTEMPTS - 1


async def _on_user_db(scenario):
    db = await aiosqlite.connect(user_db_path())
    db.row_factory = aiosqlite.Row
    try:
        return await scenario(db)
    finally:
        await db.close()


def test_cancel_during_a_code_check_connects_nothing(auth_client, fake):
    fake.needs_mfa = True
    _connect(auth_client)
    user_id = next(iter(garmin._pending))

    async def scenario(db):
        async def cancel():
            garmin.forget_pending_sign_in(user_id)

        return await _while_garmin_answers(fake, garmin.finish_sign_in(db, user_id, "123456"), cancel())

    outcome, _ = asyncio.run(_on_user_db(scenario))

    assert outcome == garmin.Outcome.CANCELLED
    assert _garmin_row() is None


def test_cancel_during_a_check_of_a_wrong_code_reports_the_cancel(fake):
    fake.needs_mfa = True

    async def scenario():
        await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)

        async def cancel():
            garmin.forget_pending_sign_in("account-a")

        return await _while_garmin_answers(fake, garmin.finish_sign_in(None, "account-a", "000000"), cancel())

    outcome, _ = asyncio.run(scenario())

    assert outcome == garmin.Outcome.CANCELLED
    assert garmin._pending == {}


@pytest.mark.parametrize(
    ("mfa_error", "code", "expected"),
    [
        (GarminUnavailable("x"), "123456", garmin.Outcome.UNAVAILABLE),
        (GarminRateLimited("x"), "123456", garmin.Outcome.THROTTLED),
        (None, "000000", garmin.Outcome.EXPIRED),
    ],
    ids=["unavailable", "throttled", "wrong-code"],
)
def test_a_code_step_that_expires_during_its_check_is_dropped(fake, monkeypatch, mfa_error, code, expected):
    fake.needs_mfa = True
    fake.mfa_error = mfa_error
    monkeypatch.setattr(garmin, "PENDING_MFA_SECONDS", 0.05)

    async def scenario():
        await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)
        return await _while_garmin_answers(fake, garmin.finish_sign_in(None, "account-a", code), asyncio.sleep(0.2))

    outcome, _ = asyncio.run(scenario())

    assert outcome == expected
    assert garmin._pending == {}, "the Garmin cookies stay in memory after the code step expired"


def test_disconnect_during_a_sign_in_connects_nothing(auth_client, fake):
    _connect(auth_client)
    user_id = "user-in-flight"

    async def scenario(db):
        return await _while_garmin_answers(
            fake, garmin.start_sign_in(db, user_id, "a@example.com", PASSWORD), garmin.disconnect(db, user_id)
        )

    outcome, during = asyncio.run(_on_user_db(scenario))

    assert during == [True]
    assert outcome == garmin.Outcome.CANCELLED
    assert _garmin_row() is None


def test_an_unavailable_sign_in_logs_its_reason(auth_client, fake, caplog):
    fake.sign_in_error = GarminUnavailable("GARMINTOKENS is set in the environment")

    _connect(auth_client)

    assert "GarminUnavailable: GARMINTOKENS is set in the environment" in caplog.text


def _stored_bytes() -> bytes:
    paths = [user_db_path(), Path(os.environ["VIRGIL_CENTRAL_DB_PATH"])]
    return b"".join(
        candidate.read_bytes()
        for path in paths
        for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-journal"))
        if candidate.exists()
    )


def test_the_password_and_pending_cookies_reach_no_store(auth_client, fake, caplog, tmp_path, monkeypatch):
    import app.services.backup as backup_module

    caplog.set_level(logging.DEBUG)
    fake.needs_mfa = True
    _connect(auth_client)
    _post(auth_client, "/settings/garmin/mfa", {"code": "000000"})
    _post(auth_client, "/settings/garmin/mfa", {"code": "123456"})
    fake.needs_mfa = False
    fake.sign_in_error = GarminUnavailable("x")
    _connect(auth_client)
    assert _garmin_row()["status"] == "connected"

    monkeypatch.setattr(backup_module, "BACKUP_DIR", tmp_path / "backups")

    async def scheduled_backup():
        db = await aiosqlite.connect(user_db_path())
        db.row_factory = aiosqlite.Row
        try:
            return await backup_module.run_backup(db)
        finally:
            await db.close()

    stores = {
        "databases": _stored_bytes(),
        "scheduled backup": asyncio.run(scheduled_backup()).read_bytes(),
        "backup download": auth_client.get("/settings/backup").content,
        "json export": auth_client.get("/settings/export/json").content,
        "csv export": auth_client.get("/settings/export/csv").content,
        "markdown export": _post(
            auth_client,
            "/settings/export",
            {"scope": "all", "sections": ["daily_logs", "training", "oura"]},
        ).content,
        "logs": caplog.text.encode(),
    }
    with sqlite3.connect(user_db_path()) as db:
        stores["job payloads"] = repr(db.execute("SELECT * FROM jobs").fetchall()).encode()

    for secret in (PASSWORD, "synthetic-sso-cookie-9", "synthetic-di-token-41"):
        leaks = [name for name, content in stores.items() if secret.encode() in content]
        assert leaks == [], f"{secret!r} reached {leaks}"
    assert all(len(content) > 0 for name, content in stores.items() if name != "job payloads")


class TestLibraryAdapter:
    """`LibraryGarminClient` against the installed garminconnect, with its network calls replaced."""

    def test_a_refused_password_raises_without_the_library_message(self, monkeypatch):
        from garminconnect import Garmin, GarminConnectAuthenticationError

        from app.services.garmin_client import LibraryGarminClient

        def refuse(self, tokenstore=None):
            raise GarminConnectAuthenticationError(
                f"Widget authentication failed: 'Invalid sign-in {self.username} {self.password}'"
            )

        monkeypatch.setattr(Garmin, "login", refuse)

        with pytest.raises(GarminSignInRefused) as raised:
            LibraryGarminClient().start_sign_in("runner@example.com", PASSWORD)

        assert PASSWORD not in str(raised.value)
        assert raised.value.__cause__ is None
        assert raised.value.__suppress_context__

    def test_mfa_state_and_bundle_come_from_the_library(self, monkeypatch):
        from garminconnect import Garmin

        from app.services.garmin_client import LibraryGarminClient

        seen = []

        def login(self, tokenstore=None):
            seen.append(self.return_on_mfa)
            return "needs_mfa", PENDING

        def resume(self, client_state, code):
            seen.append((client_state, code, self.password))
            self.client.loads(BUNDLE)
            return None, None

        monkeypatch.setattr(Garmin, "login", login)
        monkeypatch.setattr(Garmin, "resume_login", resume)
        adapter = LibraryGarminClient()

        assert adapter.start_sign_in("runner@example.com", PASSWORD) == NeedsMfa(pending_state=PENDING)
        signed_in = adapter.finish_sign_in(PENDING, "123456")

        assert seen == [True, (PENDING, "123456", None)]
        assert signed_in.token_bundle == BUNDLE

    @pytest.mark.parametrize(
        ("library_error", "expected"),
        [
            ("GarminConnectAuthenticationError", GarminTokenRefused),
            ("GarminConnectTooManyRequestsError", GarminRateLimited),
            ("GarminConnectConnectionError", GarminUnavailable),
        ],
    )
    def test_stored_tokens_errors_are_translated(self, monkeypatch, library_error, expected):
        import garminconnect
        from garminconnect import Garmin

        from app.services.garmin_client import LibraryGarminClient

        def fail(self, tokenstore=None):
            raise getattr(garminconnect, library_error)("synthetic-di-token-41 rejected")

        monkeypatch.setattr(Garmin, "login", fail)

        with pytest.raises(expected) as raised:
            LibraryGarminClient().open_session(BUNDLE)

        assert "synthetic-di-token-41" not in str(raised.value)

    def test_an_unloadable_bundle_is_a_refusal(self):
        from app.services.garmin_client import LibraryGarminClient

        with pytest.raises(GarminTokenRefused):
            LibraryGarminClient().open_session("{}")

    def test_a_shared_garmintokens_variable_blocks_sign_in(self, monkeypatch):
        from app.services.garmin_client import LibraryGarminClient

        monkeypatch.setenv("GARMINTOKENS", BUNDLE)

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().start_sign_in("runner@example.com", PASSWORD)


class _Answer:
    """A Garmin SSO response: `body` is the JSON, or the error that parsing a non-JSON page raises."""

    def __init__(self, status_code, body, text=""):
        self.status_code = status_code
        self.body = body
        self.text = text

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def _pending_portal_state() -> dict:
    return {
        "domain": "garmin.com",
        "flow": "portal",
        "method": "email",
        "login_params": {},
        "post_headers": {},
        "service_url": None,
        "csrf_token": None,
        "impersonate": None,
        "cookies": [],
    }


def _pending_widget_state() -> dict:
    return {**_pending_portal_state(), "flow": "widget", "csrf_token": "synthetic-csrf"}


def _page(title: str) -> _Answer:
    return _Answer(200, ValueError("not JSON"), text=f"<html><head><title>{title}</title></head></html>")


ACCEPTED = _Answer(200, {"responseStatus": {"type": "SUCCESSFUL"}, "serviceTicketId": "ST-synthetic-1"})


def _garmin_accepts_then_fails(monkeypatch, failure):
    """Garmin accepts the password or code; then `failure` breaks what the library does after that verdict.

    The password step runs the library's mobile strategy over plain `requests`
    (its curl_cffi twin needs the native session) with the anti-bot delay at 0.
    """
    import types

    import requests
    from garminconnect.client import Client, sso

    monkeypatch.setattr(sso, "random", types.SimpleNamespace(uniform=lambda low, high: 0))
    monkeypatch.setattr(
        Client, "_mobile_login_cffi", lambda self, e, p: self._do_mobile_login(requests.Session(), e, p)
    )
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: ACCEPTED)
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kwargs: _Answer(200, {}))
    monkeypatch.setattr(Client, "_verify_token", lambda self: True)

    def no_di_token(self, ticket, service_url=None):
        raise RuntimeError("DI token exchange rate limited")

    def di_token(self, ticket, service_url=None):
        self.di_token, self.di_refresh_token, self.di_client_id = "synthetic-di-token-41", "synthetic-refresh-41", "x"

    def settings_without_user_data(self, path, **kwargs):
        return {"displayName": "runner"} if "socialProfile" in path else {}

    if failure == "di-exchange-without-cookie":
        monkeypatch.setattr(Client, "_exchange_service_ticket", no_di_token)
    else:
        monkeypatch.setattr(Client, "_exchange_service_ticket", di_token)
        monkeypatch.setattr(Client, "connectapi", settings_without_user_data)


WRONG = _Answer(200, {"responseStatus": {"type": "INVALID_MFA_CODE"}})
DOWN = ConnectionError("network down")
PAGE = _Answer(503, ValueError("not JSON"))
BLOCKED = _Answer(429, {})
JSON_503 = _Answer(200, {"error": {"status-code": "503"}})
JSON_500 = _Answer(200, {"error": {"status-code": "500"}})
JSON_403 = _Answer(200, {"error": {"status-code": "403"}})
CAPTCHA = _Answer(200, {"responseStatus": {"type": "CAPTCHA_REQUIRED"}})


class TestLibraryCodeStep:
    """`finish_sign_in` against the library's real MFA step, with only the SSO session's HTTP replaced."""

    @pytest.mark.parametrize(
        ("answers", "expected"),
        [
            ((WRONG, WRONG), GarminSignInRefused),
            ((WRONG, DOWN), GarminSignInRefused),
            ((DOWN, DOWN), GarminUnavailable),
            ((PAGE, PAGE), GarminUnavailable),
            ((DOWN, BLOCKED), GarminUnavailable),
            ((BLOCKED, BLOCKED), GarminRateLimited),
            ((JSON_503, JSON_503), GarminUnavailable),
            ((JSON_500, DOWN), GarminUnavailable),
            ((JSON_403, JSON_403), GarminUnavailable),
            ((CAPTCHA, CAPTCHA), GarminUnavailable),
            ((CAPTCHA, WRONG), GarminSignInRefused),
        ],
        ids=[
            "wrong-code",
            "wrong-code-and-down",
            "down",
            "html-page",
            "down-and-blocked",
            "blocked",
            "json-503",
            "json-500-and-down",
            "json-403",
            "captcha",
            "captcha-and-wrong-code",
        ],
    )
    def test_only_a_verdict_from_garmin_counts_as_a_wrong_code(self, monkeypatch, answers, expected):
        import requests

        from app.services.garmin_client import LibraryGarminClient

        replies = iter(answers)

        def post(self, url, **kwargs):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(requests.Session, "post", post)

        with pytest.raises(expected) as raised:
            LibraryGarminClient().finish_sign_in(_pending_portal_state(), "123456")

        assert "123456" not in str(raised.value)
        assert raised.value.__cause__ is None

    def test_a_failing_garmin_costs_no_code(self, monkeypatch):
        import requests

        from app.services.garmin_client import LibraryGarminClient

        class PendingThenLibrary(LibraryGarminClient):
            def start_sign_in(self, email, password):
                return NeedsMfa(pending_state=_pending_portal_state())

        monkeypatch.setattr(garmin, "garmin_client", PendingThenLibrary)
        monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: JSON_503)

        async def scenario():
            await garmin.start_sign_in(None, "account-a", "a@example.com", PASSWORD)
            return [
                await garmin.finish_sign_in(None, "account-a", "123456") for _ in range(garmin.MAX_CODE_ATTEMPTS + 1)
            ]

        outcomes = asyncio.run(scenario())

        assert outcomes == [garmin.Outcome.UNAVAILABLE] * (garmin.MAX_CODE_ATTEMPTS + 1)
        assert garmin.has_pending_sign_in("account-a")

    def test_a_cookie_only_session_is_not_a_connection(self, monkeypatch):
        import requests
        from garminconnect import Garmin
        from garminconnect.client import Client

        from app.services.garmin_client import LibraryGarminClient

        def accepted(self, url, **kwargs):
            return _Answer(200, {"responseStatus": {"type": "SUCCESSFUL"}, "serviceTicketId": "ST-synthetic-1"})

        def no_di_token(self, ticket, service_url=None):
            raise RuntimeError("DI token exchange refused")

        def jwt_web_cookie(self, url, **kwargs):
            self.cookies.set("JWT_WEB", "synthetic-jwt-web", domain=".garmin.com")
            return _Answer(200, {})

        monkeypatch.setattr(requests.Session, "post", accepted)
        monkeypatch.setattr(requests.Session, "get", jwt_web_cookie)
        monkeypatch.setattr(Client, "_exchange_service_ticket", no_di_token)
        monkeypatch.setattr(Client, "_verify_token", lambda self: True)
        monkeypatch.setattr(Garmin, "_load_profile_and_settings", lambda self: None)

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().finish_sign_in(_pending_portal_state(), "123456")

    def test_a_cookie_only_sign_in_without_mfa_is_not_a_connection(self, monkeypatch):
        from garminconnect import Garmin

        from app.services.garmin_client import LibraryGarminClient

        def cookie_only(self, tokenstore=None):
            self.client.jwt_web = "synthetic-jwt-web"
            return None, None

        monkeypatch.setattr(Garmin, "login", cookie_only)

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().start_sign_in("runner@example.com", PASSWORD)

    @pytest.mark.parametrize(
        "title",
        [
            "503 Service Unavailable",
            "502 Bad Gateway",
            "sso.garmin.com | 522: Connection timed out",
            "403 Forbidden",
            "404 Not Found",
            "Request Rejected",
            "Site Maintenance",
            "Error",
            "ERROR: The request could not be satisfied",
            "Just a moment...",
            "Attention Required! | Cloudflare",
            "",
        ],
        ids=[
            "503",
            "502",
            "522",
            "403",
            "404",
            "rejected",
            "maintenance",
            "error",
            "cloudfront",
            "challenge",
            "blocked",
            "no-title",
        ],
    )
    def test_a_widget_page_other_than_the_code_page_is_not_a_wrong_code(self, monkeypatch, title):
        import requests

        from app.services.garmin_client import LibraryGarminClient

        monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: _page(title))

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().finish_sign_in(_pending_widget_state(), "123456")

    @pytest.mark.parametrize("title", ["GARMIN Authentication Application", "Enter MFA code"], ids=["app", "mfa"])
    def test_the_widget_code_page_again_is_a_wrong_code(self, monkeypatch, title):
        import requests

        from app.services.garmin_client import LibraryGarminClient

        monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: _page(title))

        with pytest.raises(GarminSignInRefused):
            LibraryGarminClient().finish_sign_in(_pending_widget_state(), "123456")

    @pytest.mark.parametrize("failure", ["di-exchange-without-cookie", "settings-without-user-data"])
    def test_an_accepted_code_that_cannot_finish_is_not_a_wrong_code(self, monkeypatch, failure):
        from app.services.garmin_client import LibraryGarminClient

        _garmin_accepts_then_fails(monkeypatch, failure)

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().finish_sign_in(_pending_portal_state(), "123456")


class TestLibraryPasswordStep:
    """`start_sign_in` against the library's real strategy chain, with only HTTP and the slow parts replaced."""

    @pytest.mark.parametrize("failure", ["di-exchange-without-cookie", "settings-without-user-data"])
    def test_an_accepted_password_that_cannot_finish_is_not_a_refusal(self, monkeypatch, failure):
        from app.services.garmin_client import LibraryGarminClient

        _garmin_accepts_then_fails(monkeypatch, failure)

        with pytest.raises(GarminUnavailable):
            LibraryGarminClient().start_sign_in("runner@example.com", PASSWORD)

    def test_a_wrong_password_is_a_refusal(self, monkeypatch):
        import requests

        from app.services.garmin_client import LibraryGarminClient

        _garmin_accepts_then_fails(monkeypatch, "di-exchange-without-cookie")
        wrong = _Answer(200, {"responseStatus": {"type": "INVALID_USERNAME_PASSWORD"}})
        monkeypatch.setattr(requests.Session, "post", lambda self, url, **kwargs: wrong)

        with pytest.raises(GarminSignInRefused) as raised:
            LibraryGarminClient().start_sign_in("runner@example.com", PASSWORD)

        assert PASSWORD not in str(raised.value)
