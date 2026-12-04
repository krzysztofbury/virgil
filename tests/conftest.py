"""Test fixtures. Env vars MUST be set before any `app.*` import -
app/config.py reads the environment at import time."""

import atexit
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

# Why: LiteLLM reads its bundled cost map, so fetched provider metadata cannot change an offline test.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"

_TMP = tempfile.mkdtemp(prefix="virgil-test-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
os.environ["VIRGIL_CENTRAL_DB_PATH"] = f"{_TMP}/central.db"
os.environ["VIRGIL_API_KEY"] = "test-key-123"  # pragma: allowlist secret - synthetic fixture
# Why: the key serves this account only, and an empty email must not pick an admin.
os.environ["VIRGIL_API_USER_EMAIL"] = "test@example.com"
os.environ["VIRGIL_ADMIN_EMAILS"] = "test@example.com"
# Why: app/config.py loads the developer's .env, which may hold a live LLM key or open registration.
os.environ["VIRGIL_INTERNAL_LLM_KEY"] = ""
os.environ["VIRGIL_REGISTRATION_OPEN"] = "false"
os.environ["VIRGIL_API_SENSITIVE"] = "false"
# Why: a background worker wake makes queue state non-deterministic; the test that covers it turns it on.
os.environ["VIRGIL_WORKER_WAKE"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.services.scheduler as scheduler  # noqa: E402
from app.main import app  # noqa: E402
from tests.helpers import TEST_EMAIL, TEST_PASSWORD, TMP, csrf_token, user_db_path  # noqa: E402


async def _scheduler_idle() -> None:
    """The background loop, minus its ticks. Its first tick fires 60 s after the
    shared app starts, mid-suite now that the suite runs longer than that, and
    queued a scheduled backup into the tests' job counts. Tests that cover the
    scheduler call scheduler_tick themselves."""


scheduler.scheduler_loop = _scheduler_idle


def _complete_onboarding() -> None:
    """Mark onboarding as done directly in the (single) user DB file."""
    conn = sqlite3.connect(user_db_path())
    try:
        conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES('onboarding_completed', '1')")
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Every TestClient request shares one client IP, so the per-IP auth limit
    (10/min) trips across unrelated tests - reset the buckets between tests."""
    import app.rate_limit as rate_limit

    rate_limit._buckets.clear()
    yield


@pytest.fixture
def sent_mail(monkeypatch) -> list:
    """Turn outgoing email on and collect each message instead of sending it."""
    from app import config
    from app.services import mailer

    sent: list = []
    monkeypatch.setattr(config, "MAIL_BACKEND", "log")
    monkeypatch.setattr(mailer, "schedule", sent.append)

    async def run_now(work):
        # Why: deferred work runs inside the request here, so a test sees its mail.
        await work

    monkeypatch.setattr(mailer, "defer", run_now)
    return sent


@pytest.fixture(scope="session")
def _app_client():
    with TestClient(app) as c:
        yield c


def _copy_database(source: Path, target: Path) -> None:
    """Overwrite target with source's content through SQLite, so the app's open
    connections see the copy instead of a file swapped from under them."""
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


class _Baseline:
    """The registry and the one account's database right after sign-up and
    onboarding. Every test that uses the app starts from a copy of it."""

    def __init__(self, signed_in: TestClient, anonymous: TestClient):
        self.signed_in = signed_in
        self.anonymous = anonymous
        self.central = Path(os.environ["VIRGIL_CENTRAL_DB_PATH"])
        self.users = TMP / "users"
        self.account = user_db_path().name
        self.saved = TMP / "baseline"
        self.saved.mkdir()
        _copy_database(self.central, self.saved / "central.db")
        _copy_database(self.users / self.account, self.saved / self.account)
        self.cookies = [(cookie.name, cookie.value, cookie.domain, cookie.path) for cookie in signed_in.cookies.jar]

    def restore(self) -> None:
        import app.routers.settings as settings_router
        import app.server_settings as server_settings

        for path in self.users.iterdir():
            if not path.name.startswith(self.account):
                path.unlink()
        _copy_database(self.saved / "central.db", self.central)
        _copy_database(self.saved / self.account, self.users / self.account)
        self.anonymous.cookies.clear()
        self.signed_in.cookies.clear()
        for name, value, domain, path in self.cookies:
            self.signed_in.cookies.set(name, value, domain=domain, path=path)
        self.anonymous.portal.call(server_settings.load)
        settings_router._feedback_sent.clear()


@pytest.fixture(scope="session")
def _baseline(_app_client):
    """Sign the test account up once, on the session's one application lifespan."""
    # Why: a second cookie jar on the session's one app lifespan keeps login state out of the anonymous client.
    authenticated = TestClient(app)
    assert _app_client.portal is not None, "the session client must own the application lifespan"
    authenticated.portal = _app_client.portal
    try:
        token = csrf_token(authenticated, "/signup")
        resp = authenticated.post(
            "/signup",
            data={
                "accept_terms": "1",
                "email": TEST_EMAIL,
                "display_name": "Test",
                "password": TEST_PASSWORD,
                "password_confirm": TEST_PASSWORD,
                "_csrf_token": token,
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303, f"Signup failed: {resp.status_code} {resp.text[:200]}"
        _complete_onboarding()
        yield _Baseline(authenticated, _app_client)
    finally:
        authenticated.close()


@pytest.fixture
def client(_baseline):
    """Anonymous client on a fresh copy of the baseline databases."""
    _baseline.restore()
    return _baseline.anonymous


@pytest.fixture
def auth_client(_baseline, client):
    """Client with a signed-up, onboarded admin user session, on fresh databases."""
    return _baseline.signed_in
