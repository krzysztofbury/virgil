import secrets
from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse

from app.feedback import error_redirect, success_redirect
from app.i18n import N_, _
from app.main import templates
from app.services.oura_api import oura_sync_freshness
from app.services.oura_baseline import baselines_for
from app.services.ranges import RANGE_WEEKS, range_context, range_start
from app.services.wearable_source import (
    SOURCE_NAMES,
    SOURCES,
    effective_primary_source,
    fallback_note,
    pick_row,
    source_order,
)
from app.user_db import get_user_db_from_request
from app.validation import OptionalFormFloat, OptionalFormInt, valid_month

router = APIRouter()

PAGE = "/wearables"
ALL_SOURCES = "all"

METRICS = [
    ("sleep_score", N_("Sleep Score"), ""),
    ("readiness", N_("Readiness"), ""),
    ("activity", N_("Activity"), ""),
    ("steps", N_("Steps"), ""),
    ("sleep_duration", N_("Sleep Duration"), "h"),
    ("deep_sleep", N_("Deep Sleep"), "h"),
    ("rem_sleep", N_("REM Sleep"), "h"),
    ("rhr", N_("Resting HR"), "bpm"),
    ("lowest_hr", N_("Lowest HR"), "bpm"),
    ("hrv", "HRV", "ms"),
    ("cardiovascular_age", N_("Cardio Age"), ""),
]
# Why: the metric names stay the page's URLs (/wearables/readiness) while the columns took the wearable names.
METRIC_COLUMNS = {
    "readiness": "readiness_score",
    "activity": "activity_score",
    "sleep_duration": "sleep_hours",
    "deep_sleep": "deep_sleep_hours",
    "rem_sleep": "rem_sleep_hours",
    "rhr": "resting_hr",
    "hrv": "hrv_avg",
}
SOURCE_COLORS = {"oura": "168, 85, 247", "garmin": "14, 165, 233"}

FITNESS_READINGS = [
    ("vo2max", N_("VO2 max"), "ml/kg/min"),
    ("fitness_age", N_("Fitness age"), ""),
    ("training_status", N_("Training status"), ""),
    ("acute_load", N_("Acute load"), ""),
    ("chronic_load", N_("Chronic load"), ""),
    ("load_balance", N_("Load balance"), ""),
    ("endurance_score", N_("Endurance score"), ""),
    ("hill_score", N_("Hill score"), ""),
    ("lactate_threshold_hr", N_("Lactate threshold HR"), "bpm"),
    ("lactate_threshold_pace", N_("Lactate threshold pace"), "/km"),
    ("cycling_ftp", N_("Cycling FTP"), "W"),
]


def _reading(row: dict) -> dict:
    if row["label"]:
        return {"display": row["label"].replace("_", " "), "label": True}
    value = row["value"]
    if row["metric"] == "lactate_threshold_pace":
        minutes, seconds = divmod(round(value), 60)
        return {"display": f"{minutes}:{seconds:02d}", "label": False}
    return {"display": f"{value:g}" if value == int(value) else f"{value:.1f}", "label": False}


def view_params(request) -> dict[str, str]:
    """The device filter and window a form came from, kept only when the page offers them."""
    params = {}
    if (source := request.query_params.get("source")) in SOURCES:
        params["source"] = source
    if (weeks := request.query_params.get("weeks")) in {str(option) for option in RANGE_WEEKS}:
        params["weeks"] = weeks
    return params


def _view_query(request) -> str:
    params = view_params(request)
    return f"?{urlencode(params)}" if params else ""


async def _sources_with_data(db) -> set[str]:
    rows = await db.execute_fetchall(
        "SELECT source FROM wearable_daily UNION SELECT source FROM wearable_monthly "
        "UNION SELECT source FROM wearable_workouts UNION SELECT source FROM wearable_fitness"
    )
    return {row["source"] for row in rows}


def _source_links(request, present: list[str], selected: str) -> list[dict]:
    kept = {key: value for key, value in request.query_params.items() if key not in ("source", "msg", "err", "job_id")}
    links = []
    for value, label in [(ALL_SOURCES, _("All devices")), *((source, SOURCE_NAMES[source]) for source in present)]:
        params = {**kept, "source": value} if value != ALL_SOURCES else kept
        query = f"?{urlencode(params)}" if params else ""
        links.append({"label": label, "href": f"{request.url.path}{query}", "active": value == selected})
    return links


async def _today_row(db, today: date, shown: list[str], primary: str) -> dict | None:
    rows = await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = ?", (today.isoformat(),))
    by_source = {row["source"]: dict(row) for row in rows if row["source"] in shown}
    return pick_row(by_source, primary)


async def _yesterday_fallback(db, today: date, row: dict | None) -> dict:
    """Activity and steps are often missing early in the day, so they fall back to yesterday's, same device."""
    if not row or (row.get("activity_score") is not None and row.get("steps") is not None):
        return {}
    rows = await db.execute_fetchall(
        "SELECT activity_score, steps FROM wearable_daily WHERE source = ? AND date = ?",
        (row["source"], (today - timedelta(days=1)).isoformat()),
    )
    if not rows:
        return {}
    return {
        key: rows[0][key] for key in ("activity_score", "steps") if row.get(key) is None and rows[0][key] is not None
    }


def _in(shown: list[str]) -> tuple[str, tuple]:
    return f"source IN ({', '.join('?' * len(shown))})", tuple(shown)


@router.get("/wearables", response_class=HTMLResponse)
@router.get("/wearables/{metric}", response_class=HTMLResponse)
async def wearables_page(
    request: Request,
    metric: str = "sleep_score",
    source: str = ALL_SOURCES,
    job_id: int | None = Query(None, ge=1),
):
    db = get_user_db_from_request(request)
    primary = await effective_primary_source(db)
    present = [s for s in source_order(primary) if s in await _sources_with_data(db)]
    selected = source if source in SOURCES else ALL_SOURCES
    shown = (present or [primary]) if selected == ALL_SOURCES else [selected]
    in_shown, shown_args = _in(shown)
    several = len(present) > 1

    metric_info = next((m for m in METRICS if m[0] == metric), METRICS[0])
    metric = metric_info[0]
    column = METRIC_COLUMNS.get(metric, metric)
    monthly_rows = [
        dict(r)
        for r in await db.execute_fetchall(
            f"SELECT * FROM wearable_monthly WHERE {in_shown} ORDER BY month",  # noqa: S608
            shown_args,
        )
    ]
    labels = sorted({r["month"] for r in monthly_rows})
    monthly_series = []
    for s in shown:
        by_month = {r["month"]: r.get(column) for r in monthly_rows if r["source"] == s}
        if any(value is not None for value in by_month.values()):
            monthly_series.append(
                {"label": SOURCE_NAMES[s], "color": SOURCE_COLORS[s], "values": [by_month.get(m) for m in labels]}
            )

    today = date.today()
    today_row = await _today_row(db, today, shown, primary)
    baseline = (await baselines_for(db, today, today_row, ("readiness_score",))).get("readiness_score") or {
        "today": None
    }

    window = range_context(request, "compare-metrics")
    since = range_start(window["range_weeks"], today).isoformat()
    daily_rows = [
        dict(r)
        for r in await db.execute_fetchall(
            f"SELECT * FROM wearable_daily WHERE {in_shown} AND date >= ? ORDER BY date DESC",  # noqa: S608
            (*shown_args, since),
        )
    ]
    order = {s: i for i, s in enumerate(shown)}
    daily_rows.sort(key=lambda r: order[r["source"]])
    daily_rows.sort(key=lambda r: r["date"], reverse=True)
    sources_with_days = {
        r["source"]
        for r in await db.execute_fetchall(
            f"SELECT DISTINCT source FROM wearable_daily WHERE {in_shown}",  # noqa: S608
            shown_args,
        )
    }
    daily_trends = []
    for s in shown:
        if s not in sources_with_days:
            continue
        days = [r for r in reversed(daily_rows) if r["source"] == s]
        daily_trends.append(
            {
                "source": s,
                "name": SOURCE_NAMES[s],
                "labels": [r["date"][5:] for r in days],
                "hrv": [r.get("hrv_avg") for r in days],
                "sleep": [r.get("sleep_score") for r in days],
                "readiness": [r.get("readiness_score") for r in days],
                "rhr": [r.get("resting_hr") for r in days],
            }
        )

    garmin = None
    if "garmin" in shown and "garmin" in present:
        days = [r for r in reversed(daily_rows) if r["source"] == "garmin"]
        battery = {key: [r.get(f"body_battery_{key}") for r in days] for key in ("morning", "high", "low")}
        latest = {
            r["metric"]: dict(r)
            for r in await db.execute_fetchall(
                "SELECT metric, value, label, date FROM wearable_fitness WHERE source = 'garmin' ORDER BY date"
            )
        }
        garmin = {
            "labels": [r["date"][5:] for r in days],
            "battery": battery,
            "has_battery": any(v is not None for values in battery.values() for v in values),
            "fitness": [
                {"name": name, "unit": unit, "date": latest[key]["date"], **_reading(latest[key])}
                for key, name, unit in FITNESS_READINGS
                if key in latest and (latest[key]["value"] is not None or latest[key]["label"])
            ],
        }

    workouts = [
        dict(r)
        for r in await db.execute_fetchall(
            f"SELECT * FROM wearable_workouts WHERE {in_shown} AND date >= ? "  # noqa: S608
            "ORDER BY date DESC, start_datetime DESC, id DESC",
            (*shown_args, since),
        )
    ]

    oura_row = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
    oura_connected = oura_row[0]["status"] == "connected" if oura_row else False
    garmin_row = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'garmin'")
    garmin_connected = garmin_row[0]["status"] == "connected" if garmin_row else False

    from app.routers.jobs import current_job_view
    from app.routers.settings import garmin_waits_until

    garmin_sync = garmin_connected and selected in (ALL_SOURCES, "garmin")

    kept = {key: value for key, value in request.query_params.items() if key in ("source", "weeks")}
    return templates.TemplateResponse(
        request,
        "wearables.html",
        {
            "request": request,
            "metrics": METRICS,
            "current_metric": metric,
            "metric_name": _(metric_info[1]),
            "metric_unit": metric_info[2],
            "metric_href": f"{PAGE}/{{value}}" + (f"?{urlencode(kept)}" if kept else "") + "#metric-content",
            "labels": labels,
            "monthly_series": monthly_series,
            "monthly_rows": sorted(monthly_rows, key=lambda r: (r["month"], -order[r["source"]]), reverse=True),
            "name_devices": len(shown) > 1,
            "source_links": _source_links(request, present, selected) if several else [],
            "source_names": SOURCE_NAMES,
            "form_sources": [(s, SOURCE_NAMES[s]) for s in source_order(primary)],
            "form_source": selected if selected in SOURCES else primary,
            "oura_connected": oura_connected and "oura" in shown,
            "garmin_sync": garmin_sync,
            "garmin_waits_until": await garmin_waits_until(db) if garmin_sync else None,
            "view_query": _view_query(request),
            "oura_freshness": await oura_sync_freshness(db) if "oura" in shown else None,
            **window,
            "current_job": await current_job_view(db, job_id),
            "job_nonce": secrets.token_hex(16),
            "today_row": today_row,
            "today_fallback": await fallback_note(db, today_row) if selected == ALL_SOURCES else None,
            "baseline": baseline,
            "yesterday_fallback": await _yesterday_fallback(db, today, today_row),
            "daily_rows": daily_rows,
            "daily_trends": daily_trends,
            "garmin": garmin,
            "workouts": workouts,
        },
    )


def _valid_source(value: str) -> bool:
    return value in SOURCES


@router.post("/wearables/save")
async def save_month(
    request: Request,
    month: str = Form(...),
    source: str = Form(""),
    sleep_score: OptionalFormFloat = None,
    readiness: OptionalFormFloat = None,
    activity: OptionalFormFloat = None,
    steps: OptionalFormInt = None,
    sleep_duration: OptionalFormFloat = None,
    deep_sleep: OptionalFormFloat = None,
    rem_sleep: OptionalFormFloat = None,
    rhr: OptionalFormFloat = None,
    lowest_hr: OptionalFormFloat = None,
    hrv: OptionalFormFloat = None,
    cardiovascular_age: OptionalFormInt = None,
    stress_normal: OptionalFormInt = None,
    stress_stressful: OptionalFormInt = None,
    stress_restored: OptionalFormInt = None,
    notes: str = Form(""),
):
    back = PAGE + _view_query(request)
    if not valid_month(month):
        return error_redirect(request, back, _("Invalid month."))
    db = get_user_db_from_request(request)
    source = source.strip() or await effective_primary_source(db)
    if not _valid_source(source):
        return error_redirect(request, back, _("Choose one of the listed devices."))
    await db.execute(
        """
        INSERT INTO wearable_monthly (month, source, sleep_score, readiness_score, activity_score, steps,
            sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg,
            cardiovascular_age, stress_low_min, stress_high_min, stress_rest_min, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(month, source) DO UPDATE SET
            sleep_score=excluded.sleep_score, readiness_score=excluded.readiness_score,
            activity_score=excluded.activity_score, steps=excluded.steps,
            sleep_hours=excluded.sleep_hours, deep_sleep_hours=excluded.deep_sleep_hours,
            rem_sleep_hours=excluded.rem_sleep_hours, resting_hr=excluded.resting_hr, lowest_hr=excluded.lowest_hr,
            hrv_avg=excluded.hrv_avg, cardiovascular_age=excluded.cardiovascular_age,
            stress_low_min=excluded.stress_low_min, stress_high_min=excluded.stress_high_min,
            stress_rest_min=excluded.stress_rest_min, notes=excluded.notes
    """,
        (
            month,
            source,
            sleep_score,
            readiness,
            activity,
            steps,
            sleep_duration,
            deep_sleep,
            rem_sleep,
            rhr,
            lowest_hr,
            hrv,
            cardiovascular_age,
            stress_normal,
            stress_stressful,
            stress_restored,
            notes,
        ),
    )
    await db.commit()
    return success_redirect(request, back, _("{device} month saved.").format(device=SOURCE_NAMES[source]))


@router.post("/wearables/delete")
async def delete_month(request: Request, month: str = Form(...), source: str = Form(...)):
    back = PAGE + _view_query(request)
    if not valid_month(month):
        return error_redirect(request, back, _("Invalid month."))
    if not _valid_source(source):
        return error_redirect(request, back, _("Choose one of the listed devices."))
    db = get_user_db_from_request(request)
    cursor = await db.execute("DELETE FROM wearable_monthly WHERE source = ? AND month = ?", (source, month))
    if cursor.rowcount != 1:
        await db.rollback()
        return error_redirect(request, back, _("{device} month not found.").format(device=SOURCE_NAMES[source]))
    await db.commit()
    return success_redirect(request, back, _("{device} month deleted.").format(device=SOURCE_NAMES[source]))
