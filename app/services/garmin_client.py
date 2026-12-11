"""The boundary to Garmin Connect: the only module that imports `garminconnect`.

Garmin offers no self-serve API, so this adapter signs in as the person through
the unofficial `garminconnect` library. The rest of Virgil sees only
`GarminClient`, its results and its errors, so another client (the official
Health API, say) can replace this module alone; the readers below hand back
`wearable_*` columns, never the library's JSON. Every call blocks on the
network; `app/services/garmin.py` runs it on its own Garmin thread pool, never
on asyncio's default one, which password checks use.
"""

import ast
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol


@dataclass(frozen=True)
class SignedIn:
    """Garmin accepted the sign-in. `token_bundle` is secret: store it encrypted."""

    token_bundle: str = field(repr=False)


@dataclass(frozen=True)
class NeedsMfa:
    """Garmin asked for a code. `pending_state` holds Garmin session cookies: treat it like a password."""

    pending_state: dict = field(repr=False)


@dataclass(frozen=True)
class GarminSession:
    """A signed-in session for reading data, and the token bundle as it stands after any refresh."""

    api: Any
    token_bundle: str = field(repr=False)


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
            status, pending_state = _translated(garmin.login, refusal=GarminSignInRefused, judged=_refused_the_password)
            if status == "needs_mfa":
                return NeedsMfa(pending_state=pending_state)
            return _signed_in(garmin)
        finally:
            garmin.password = None

    def finish_sign_in(self, pending_state: dict, code: str) -> SignedIn:
        from garminconnect import Garmin

        garmin = Garmin()
        _translated(garmin.resume_login, pending_state, code, refusal=GarminSignInRefused, judged=_refused_the_code)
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


_PASSWORD_VERDICT = re.compile(
    r"401 Unauthorized \(Invalid Username or Password\)|Widget authentication failed: .*", re.DOTALL
)
_NO_VERDICT = re.compile(
    r"connection error.*|HTTP \d+( non-JSON)?|429 in JSON body|403|5\d\d|CAPTCHA_REQUIRED|unknown", re.DOTALL
)
_CODE_PAGE_TITLE = re.compile(r"authentication application|mfa", re.IGNORECASE)


def _refused_the_password(message: str) -> bool:
    """Whether a failed sign-in is Garmin's verdict on the email and password.

    `garminconnect` 0.3.22 raises the same authentication error after Garmin
    accepted the password (a failed token exchange, an invalid profile), so
    only its invalid-credentials messages count.
    """
    return _PASSWORD_VERDICT.fullmatch(message) is not None


def _refused_the_code(message: str) -> bool:
    """Whether a failed MFA step had at least one answer from Garmin about the code itself.

    `garminconnect` 0.3.22 raises the same authentication error for a wrong
    code, for endpoints that could not be reached, were blocked, failed or
    answered a page instead of JSON (its message lists one `"<url>: <reason>"`
    per endpoint), for any other page in the widget flow, and after Garmin
    accepted the code. Only an endpoint answer outside the no-verdict list, or
    the widget's code page shown again, count: the same title markers the
    library uses to recognize that page.
    """
    widget = "Widget MFA failed: "
    if message.startswith(widget):
        return _CODE_PAGE_TITLE.search(message.removeprefix(widget)) is not None
    endpoints = "MFA verification failed: "
    if not message.startswith(endpoints):
        return False
    try:
        failures = ast.literal_eval(message.removeprefix(endpoints))
    except ValueError, SyntaxError:
        return False
    reasons = [str(failure).partition(": ")[2] for failure in failures]
    return any(not _NO_VERDICT.fullmatch(reason) for reason in reasons)


def _translated(call, *args, refusal: type[GarminError], judged=lambda message: True):
    """Run a library call and raise this module's errors, without the library's message or cause.

    `judged` reads the library's authentication error and says whether Garmin
    actually refused; when it did not, the error is `GarminUnavailable`.
    Stored tokens have no such check: any authentication error is a refusal.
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


DAILY_GROUPS: dict[str, tuple[str, ...]] = {
    "summary": (
        "steps",
        "active_calories",
        "total_calories",
        "floors",
        "intensity_minutes_moderate",
        "intensity_minutes_vigorous",
        "resting_hr",
        "lowest_hr",
        "stress_high_min",
        "stress_medium_min",
        "stress_low_min",
        "stress_rest_min",
        "stress_avg",
        "body_battery_morning",
        "body_battery_high",
        "body_battery_low",
        "body_battery_charged",
        "body_battery_drained",
    ),
    "sleep": (
        "sleep_score",
        "sleep_hours",
        "deep_sleep_hours",
        "rem_sleep_hours",
        "light_sleep_hours",
        "awake_hours",
        "bedtime",
        "wake_time",
        "sleep_respiration",
        "spo2_avg",
        "spo2_low",
    ),
    "hrv": ("hrv_avg", "hrv_status"),
    "readiness": ("readiness_score", "recovery_hours"),
}


@dataclass(frozen=True)
class GarminDay:
    """One calendar day in `wearable_daily` columns. `ok_groups` names the `DAILY_GROUPS` Garmin answered."""

    date: str
    values: dict[str, Any]
    ok_groups: frozenset[str]


@dataclass(frozen=True)
class FitnessReading:
    value: float | None
    label: str | None


def read_day(session: GarminSession, day: str) -> GarminDay:
    """Read one day. A group Garmin could not answer is left out; a throttle or a refused token raises."""
    api = session.api
    values: dict[str, Any] = {}
    ok: set[str] = set()
    readers = {
        "summary": lambda: _summary_columns(_read(api.get_user_summary, day)),
        "sleep": lambda: _sleep_columns(_read(api.get_sleep_data, day)),
        "hrv": lambda: _hrv_columns(_read(api.get_hrv_data, day)),
        "readiness": lambda: _readiness_columns(_read(api.get_training_readiness, day)),
    }
    for group, reader in readers.items():
        try:
            values.update(reader())
        except GarminUnavailable:
            continue
        ok.add(group)
    return GarminDay(date=day, values=values, ok_groups=frozenset(ok))


def read_workouts(session: GarminSession, start: str, end: str) -> list[dict[str, Any]]:
    """Activities started from `start` to `end`, in `wearable_workouts` columns."""
    activities = _read(session.api.get_activities_by_date, start, end) or []
    return [workout for item in activities if (workout := _workout(item)) is not None]


@dataclass(frozen=True)
class FitnessRead:
    """The slow-moving readings Garmin gave, and how many of the reading calls it answered."""

    readings: dict[str, FitnessReading]
    answered: int
    unanswered: int


def read_fitness(session: GarminSession, day: str) -> FitnessRead:
    """The slow-moving readings as of `day`. A metric the account has no reading for is left out."""
    api = session.api
    readings: dict[str, FitnessReading] = {}
    unanswered = 0
    readers = (
        lambda: _training_status_readings(_read(api.get_training_status, day)),
        lambda: _fitness_age_readings(_read(api.get_fitnessage_data, day)),
        lambda: _score_reading("endurance_score", _read(api.get_endurance_score, day)),
        lambda: _score_reading("hill_score", _read(api.get_hill_score, day)),
        lambda: _lactate_readings(_read(api.get_lactate_threshold)),
        lambda: _ftp_readings(_read(api.get_cycling_ftp)),
    )
    for reader in readers:
        try:
            readings.update(reader())
        except GarminUnavailable:
            unanswered += 1
    return FitnessRead(
        readings={metric: reading for metric, reading in readings.items() if reading != FitnessReading(None, None)},
        answered=len(readers) - unanswered,
        unanswered=unanswered,
    )


def _read(call, *args):
    return _translated(call, *args, refusal=GarminTokenRefused)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _whole(value: Any) -> int | None:
    number = _number(value)
    return round(number) if number is not None else None


def _per(value: Any, divisor: float) -> float | None:
    number = _number(value)
    return round(number / divisor, 2) if number is not None else None


def _summary_columns(summary: Any) -> dict[str, Any]:
    if not isinstance(summary, dict):
        raise GarminUnavailable(f"{GarminUnavailable.__doc__} (daily summary)")
    stress = _number(summary.get("averageStressLevel"))
    return {
        "steps": _whole(summary.get("totalSteps")),
        "active_calories": _number(summary.get("activeKilocalories")),
        "total_calories": _number(summary.get("totalKilocalories")),
        "floors": _number(summary.get("floorsAscended")),
        "intensity_minutes_moderate": _whole(summary.get("moderateIntensityMinutes")),
        "intensity_minutes_vigorous": _whole(summary.get("vigorousIntensityMinutes")),
        "resting_hr": _number(summary.get("restingHeartRate")),
        "lowest_hr": _number(summary.get("minHeartRate")),
        "stress_high_min": _per(summary.get("highStressDuration"), 60),
        "stress_medium_min": _per(summary.get("mediumStressDuration"), 60),
        "stress_low_min": _per(summary.get("lowStressDuration"), 60),
        "stress_rest_min": _per(summary.get("restStressDuration"), 60),
        # Why: Garmin sends -1 or -2 for the average when the watch had too little data for a stress level.
        "stress_avg": stress if stress is not None and stress >= 0 else None,
        "body_battery_morning": _whole(summary.get("bodyBatteryAtWakeTime")),
        "body_battery_high": _whole(summary.get("bodyBatteryHighestValue")),
        "body_battery_low": _whole(summary.get("bodyBatteryLowestValue")),
        "body_battery_charged": _whole(summary.get("bodyBatteryChargedValue")),
        "body_battery_drained": _whole(summary.get("bodyBatteryDrainedValue")),
    }


def _clock(local_millis: Any) -> str | None:
    """HH:MM of a Garmin `*TimestampLocal`, which is local wall time written as if it were UTC."""
    number = _number(local_millis)
    if number is None:
        return None
    return datetime.fromtimestamp(number / 1000, UTC).strftime("%H:%M")


def _sleep_columns(sleep: Any) -> dict[str, Any]:
    dto = sleep.get("dailySleepDTO") if isinstance(sleep, dict) else None
    if not isinstance(dto, dict):
        return {}
    scores = dto.get("sleepScores")
    overall = scores.get("overall") if isinstance(scores, dict) else None
    return {
        "sleep_score": _whole(overall.get("value")) if isinstance(overall, dict) else None,
        "sleep_hours": _per(dto.get("sleepTimeSeconds"), 3600),
        "deep_sleep_hours": _per(dto.get("deepSleepSeconds"), 3600),
        "rem_sleep_hours": _per(dto.get("remSleepSeconds"), 3600),
        "light_sleep_hours": _per(dto.get("lightSleepSeconds"), 3600),
        "awake_hours": _per(dto.get("awakeSleepSeconds"), 3600),
        "bedtime": _clock(dto.get("sleepStartTimestampLocal")),
        "wake_time": _clock(dto.get("sleepEndTimestampLocal")),
        "sleep_respiration": _number(dto.get("averageRespirationValue")),
        "spo2_avg": _number(dto.get("averageSpO2Value")),
        "spo2_low": _number(dto.get("lowestSpO2Value")),
    }


def _hrv_columns(hrv: Any) -> dict[str, Any]:
    summary = hrv.get("hrvSummary") if isinstance(hrv, dict) else None
    if not isinstance(summary, dict):
        return {}
    status = summary.get("status")
    return {
        "hrv_avg": _number(summary.get("lastNightAvg")),
        "hrv_status": status.lower() if isinstance(status, str) and status else None,
    }


def _readiness_columns(snapshots: Any) -> dict[str, Any]:
    """Training Readiness only: Body Battery is a different measure and never fills `readiness_score`."""
    if isinstance(snapshots, dict):
        snapshots = [snapshots]
    if not isinstance(snapshots, list):
        return {}
    entries = [entry for entry in snapshots if isinstance(entry, dict)]
    morning = next((entry for entry in entries if entry.get("inputContext") == "AFTER_WAKEUP_RESET"), None)
    entry = morning or (entries[0] if entries else None)
    if entry is None:
        return {}
    return {"readiness_score": _whole(entry.get("score")), "recovery_hours": _per(entry.get("recoveryTime"), 60)}


def _workout(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict) or item.get("activityId") is None:
        return None
    try:
        started = datetime.fromisoformat(str(item.get("startTimeLocal")))
    except ValueError:
        return None
    activity_type = item.get("activityType")
    activity = activity_type.get("typeKey") if isinstance(activity_type, dict) else None
    seconds = _number(item.get("duration"))
    rpe = _number(item.get("directWorkoutRpe"))
    feel = _number(item.get("directWorkoutFeel"))
    return {
        "source_id": str(item["activityId"]),
        "date": started.date().isoformat(),
        "activity": activity if isinstance(activity, str) and activity else "other",
        "start_datetime": started.isoformat(),
        "end_datetime": (started + timedelta(seconds=seconds)).isoformat() if seconds is not None else None,
        "duration_minutes": round(seconds / 60) if seconds is not None else 0,
        "distance_meters": _number(item.get("distance")),
        "calories": _number(item.get("calories")),
        "avg_hr": _number(item.get("averageHR")),
        "max_hr": _number(item.get("maxHR")),
        "aerobic_effect": _number(item.get("aerobicTrainingEffect")),
        "anaerobic_effect": _number(item.get("anaerobicTrainingEffect")),
        "training_load": _number(item.get("activityTrainingLoad")),
        # Why: Garmin keeps RPE as 10-100 and feel as 0-100 in steps of 25; Virgil shows RPE 1-10 and feel 1-5.
        "perceived_effort": round(rpe / 10) if rpe is not None else None,
        "feel": round(feel / 25) + 1 if feel is not None else None,
    }


def _device_entry(by_device: Any) -> dict:
    """The primary training device's entry from a map keyed by device id, else the first."""
    entries = [entry for entry in by_device.values() if isinstance(entry, dict)] if isinstance(by_device, dict) else []
    return next((entry for entry in entries if entry.get("primaryTrainingDevice")), entries[0] if entries else {})


def _phrase(value: Any) -> str | None:
    """`PRODUCTIVE_3` -> `productive`: the number only picks Garmin's wording of the same status."""
    if not isinstance(value, str) or not value:
        return None
    return re.sub(r"_\d+$", "", value).lower()


def _training_status_readings(status: Any) -> dict[str, FitnessReading]:
    if not isinstance(status, dict):
        return {}
    vo2 = (status.get("mostRecentVO2Max") or {}).get("generic") or {}
    latest = _device_entry((status.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData"))
    load = latest.get("acuteTrainingLoadDTO") or {}
    balance = _device_entry((status.get("mostRecentTrainingLoadBalance") or {}).get("metricsTrainingLoadBalanceDTOMap"))
    return {
        "vo2max": FitnessReading(_number(vo2.get("vo2MaxPreciseValue") or vo2.get("vo2MaxValue")), None),
        "training_status": FitnessReading(None, _phrase(latest.get("trainingStatusFeedbackPhrase"))),
        "acute_load": FitnessReading(_number(load.get("dailyTrainingLoadAcute")), None),
        "chronic_load": FitnessReading(_number(load.get("dailyTrainingLoadChronic")), None),
        "load_balance": FitnessReading(None, _phrase(balance.get("trainingBalanceFeedbackPhrase"))),
    }


def _fitness_age_readings(data: Any) -> dict[str, FitnessReading]:
    if not isinstance(data, dict):
        return {}
    age = _number(data.get("fitnessAge"))
    return {"fitness_age": FitnessReading(round(age, 1) if age is not None else None, None)}


def _score_reading(metric: str, data: Any) -> dict[str, FitnessReading]:
    if not isinstance(data, dict):
        return {}
    return {metric: FitnessReading(_number(data.get("overallScore")), None)}


def _lactate_readings(data: Any) -> dict[str, FitnessReading]:
    entry = data.get("speed_and_heart_rate") if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        return {}
    speed = _number(entry.get("speed"))
    # Why: the latest lactate threshold speed comes in tens of metres per second (0.35 is 3.5 m/s); the pace is seconds per km.
    pace = round(1000 / (speed * 10)) if speed is not None and speed > 0 else None
    return {
        "lactate_threshold_hr": FitnessReading(_number(entry.get("heartRate")), None),
        "lactate_threshold_pace": FitnessReading(pace, None),
    }


def _ftp_readings(data: Any) -> dict[str, FitnessReading]:
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return {}
    return {"cycling_ftp": FitnessReading(_number(data.get("functionalThresholdPower")), None)}
