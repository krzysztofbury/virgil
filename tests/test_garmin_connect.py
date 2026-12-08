"""Connecting Garmin from Settings > Connections: sign-in, the MFA step, disconnect and a refused token.

Garmin itself is replaced by `FakeGarmin` at the adapter boundary
(`app.services.garmin.garmin_client`); the adapter's own translation of the
library's errors is covered at the end against the installed `garminconnect`.
"""

import asyncio
import logging
import os
import sqlite3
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

    def _note(self, *call):
        self.calls.append(call)
        try:
            asyncio.get_running_loop()
            self.ran_on_event_loop = True
        except RuntimeError:
            pass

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


@pytest.fixture(autouse=True)
def _fresh_sign_in_state():
    garmin._pending.clear()
    garmin._attempts.clear()
    yield
    garmin._pending.clear()
    garmin._attempts.clear()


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
        db.execute("INSERT INTO oura_daily (date, sleep_score) VALUES ('2026-12-01', 81)")
    _connect(auth_client)

    response = _post(auth_client, "/settings/garmin/disconnect")

    assert "msg=Garmin+disconnected" in response.headers["location"]
    assert _garmin_row() is None
    with sqlite3.connect(user_db_path()) as db:
        assert db.execute("SELECT status FROM integrations WHERE provider = 'oura'").fetchone() == ("connected",)
        assert db.execute("SELECT sleep_score FROM oura_daily").fetchall() == [(81,)]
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

    session = asyncio.run(_open_session_on_user_db())

    assert session.token_bundle == fake.refreshed_bundle
    assert decrypt(_garmin_row()["access_token_enc"]) == fake.refreshed_bundle
    assert not fake.ran_on_event_loop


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
    clock[0] += garmin.SIGN_IN_WINDOW_SECONDS

    assert asyncio.run(attempt()) == garmin.Outcome.REFUSED


def test_pending_sign_ins_are_bounded(fake, monkeypatch):
    fake.needs_mfa = True
    monkeypatch.setattr(garmin, "MAX_PENDING_SIGN_INS", 3)

    async def scenario():
        for n in range(5):
            await garmin.start_sign_in(None, f"account-{n}", "a@example.com", PASSWORD)

    asyncio.run(scenario())

    assert sorted(garmin._pending) == ["account-2", "account-3", "account-4"]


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
            raise GarminConnectAuthenticationError(f"401 for {self.username} {self.password}")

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
