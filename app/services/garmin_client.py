"""The boundary to Garmin Connect: the only module that imports `garminconnect`.

Garmin offers no self-serve API, so this adapter signs in as the person through
the unofficial `garminconnect` library. The rest of Virgil sees only
`GarminClient`, its results and its errors, so another client (the official
Health API, say) can replace this module alone. Every call blocks on the
network; callers run it with `asyncio.to_thread`.
"""

import ast
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class SignedIn:
    """Garmin accepted the sign-in. `token_bundle` is secret: store it encrypted."""

    token_bundle: str


@dataclass(frozen=True)
class NeedsMfa:
    """Garmin asked for a code. `pending_state` holds Garmin session cookies: treat it like a password."""

    pending_state: dict


@dataclass(frozen=True)
class GarminSession:
    """A signed-in session for reading data, and the token bundle as it stands after any refresh."""

    api: Any
    token_bundle: str


class GarminError(Exception):
    """Base class. Messages never carry the password, a code, a token or a cookie."""


class GarminSignInRefused(GarminError):
    """Garmin refused the email and password, or the code."""


class GarminTokenRefused(GarminError):
    """Garmin no longer accepts the stored tokens; the person has to sign in again."""


class GarminRateLimited(GarminError):
    """Garmin is throttling this client."""


class GarminUnavailable(GarminError):
    """Garmin could not be reached or answered in a way the client does not understand."""


class GarminClient(Protocol):
    def start_sign_in(self, email: str, password: str) -> SignedIn | NeedsMfa: ...

    def finish_sign_in(self, pending_state: dict, code: str) -> SignedIn: ...

    def open_session(self, token_bundle: str) -> GarminSession: ...


class LibraryGarminClient:
    """`GarminClient` on `garminconnect`. Each call uses a fresh library instance, so none keeps a password."""

    def start_sign_in(self, email: str, password: str) -> SignedIn | NeedsMfa:
        from garminconnect import Garmin

        # Why: the library signs in with GARMINTOKENS instead of the password when it is set, which would connect every account to one Garmin login.
        if os.environ.get("GARMINTOKENS"):
            raise GarminUnavailable("GARMINTOKENS is set in the environment; unset it to sign in per account")
        garmin = Garmin(email=email, password=password, return_on_mfa=True)
        try:
            status, pending_state = _translated(garmin.login, refusal=GarminSignInRefused)
            if status == "needs_mfa":
                return NeedsMfa(pending_state=pending_state)
            return _signed_in(garmin)
        finally:
            garmin.password = None

    def finish_sign_in(self, pending_state: dict, code: str) -> SignedIn:
        from garminconnect import Garmin

        garmin = Garmin()
        _translated(
            garmin.resume_login, pending_state, code, refusal=GarminSignInRefused, judged=_garmin_judged_the_code
        )
        return _signed_in(garmin)

    def open_session(self, token_bundle: str) -> GarminSession:
        from garminconnect import Garmin

        garmin = Garmin()
        _translated(garmin.login, token_bundle, refusal=GarminTokenRefused)
        return GarminSession(api=garmin, token_bundle=garmin.client.dumps())


def _signed_in(garmin) -> SignedIn:
    # Why: when the DI token exchange fails the library signs in with a JWT_WEB cookie that `dumps()` does not keep, so the stored bundle could never open a session.
    if not garmin.client.di_token:
        raise GarminUnavailable(f"{GarminUnavailable.__doc__} (signed in without a token Virgil can store)")
    return SignedIn(token_bundle=garmin.client.dumps())


_NO_VERDICT = re.compile(r"connection error.*|HTTP \d+( non-JSON)?|429 in JSON body|unknown", re.DOTALL)


def _garmin_judged_the_code(message: str) -> bool:
    """Whether a failed MFA step had at least one answer from Garmin about the code itself.

    `garminconnect` 0.3.22 raises the same authentication error for a wrong code
    and for endpoints that could not be reached, were blocked or answered a page
    instead of JSON; its message lists one `"<url>: <reason>"` per endpoint.
    """
    prefix = "MFA verification failed: "
    if not message.startswith(prefix):
        return True
    try:
        failures = ast.literal_eval(message.removeprefix(prefix))
    except (ValueError, SyntaxError):
        return True
    reasons = [str(failure).partition(": ")[2] for failure in failures]
    return any(not _NO_VERDICT.fullmatch(reason) for reason in reasons)


def _translated(call, *args, refusal: type[GarminError], judged=lambda message: True):
    """Run a library call and raise this module's errors, without the library's message or cause.

    `judged` reads the library's authentication error and says whether Garmin
    actually refused; when it did not, the error is `GarminUnavailable`.
    """
    from garminconnect import (
        GarminConnectAuthenticationError,
        GarminConnectConnectionError,
        GarminConnectTooManyRequestsError,
    )

    try:
        return call(*args)
    except GarminConnectAuthenticationError as error:
        if judged(str(error)):
            raise refusal(refusal.__doc__) from None
        raise GarminUnavailable(f"{GarminUnavailable.__doc__} (Garmin gave no verdict)") from None
    except GarminConnectTooManyRequestsError:
        raise GarminRateLimited(GarminRateLimited.__doc__) from None
    except GarminConnectConnectionError:
        raise GarminUnavailable(GarminUnavailable.__doc__) from None
    except Exception as error:
        raise GarminUnavailable(f"{GarminUnavailable.__doc__} ({type(error).__name__})") from None
