import logging
import secrets
from datetime import date, timedelta

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse

from app.feedback import error_redirect, success_redirect
from app.i18n import N_, _
from app.main import templates
from app.services.oura_api import oura_sync_freshness
from app.services.oura_baseline import BASELINE_DAYS, BASELINE_TOLERANCE, readiness_baseline  # noqa: F401 - BASELINE_TOLERANCE re-exported for tests
from app.services.ranges import range_context, range_start
from app.user_db import get_user_db_from_request
from app.validation import OptionalFormFloat, OptionalFormInt, valid_month

logger = logging.getLogger(__name__)


router = APIRouter()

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
# Why: the metric names stay the page's URLs (/oura/readiness) while the columns took the wearable names.
METRIC_COLUMNS = {
    "readiness": "readiness_score",
    "activity": "activity_score",
    "sleep_duration": "sleep_hours",
    "deep_sleep": "deep_sleep_hours",
    "rem_sleep": "rem_sleep_hours",
    "rhr": "resting_hr",
    "hrv": "hrv_avg",
}


@router.get("/oura", response_class=HTMLResponse)
@router.get("/oura/{metric}", response_class=HTMLResponse)
async def oura_page(request: Request, metric: str = "sleep_score", job_id: int | None = Query(None, ge=1)):
    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT * FROM wearable_monthly WHERE source = 'oura' ORDER BY month")
    data = [dict(r) for r in rows]

    labels = [d["month"] for d in data]
    column = METRIC_COLUMNS.get(metric, metric)
    values = [d.get(column) for d in data]

    metric_info = next((m for m in METRICS if m[0] == metric), METRICS[0])

    oura_row = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
    oura_connected = oura_row[0]["status"] == "connected" if oura_row else False

    from app.routers.jobs import current_job_view

    current_job = await current_job_view(db, job_id)

    # Why: activity and steps are often missing early in the day, so they fall back to yesterday.
    today_str = date.today().isoformat()
    today_row = await db.execute_fetchall(
        "SELECT * FROM wearable_daily WHERE source = 'oura' AND date = ?", (today_str,)
    )
    oura_today = dict(today_row[0]) if today_row else None
    yesterday_fallback = {}
    if oura_today and (oura_today.get("activity_score") is None or oura_today.get("steps") is None):
        yesterday_str = (date.today() - timedelta(days=1)).isoformat()
        yd_row = await db.execute_fetchall(
            "SELECT activity_score, steps FROM wearable_daily WHERE source = 'oura' AND date = ?", (yesterday_str,)
        )
        if yd_row:
            yd = dict(yd_row[0])
            if oura_today.get("activity_score") is None and yd.get("activity_score") is not None:
                yesterday_fallback["activity_score"] = yd["activity_score"]
            if oura_today.get("steps") is None and yd.get("steps") is not None:
                yesterday_fallback["steps"] = yd["steps"]

    # Why: whatever window is chosen, the baseline is the latest scored days of the 30 before today.
    baseline_rows = await db.execute_fetchall(
        "SELECT readiness_score FROM wearable_daily WHERE source = 'oura' AND date < ? AND date >= ? "
        "AND readiness_score IS NOT NULL ORDER BY date DESC LIMIT ?",
        (today_str, (date.today() - timedelta(days=30)).isoformat(), BASELINE_DAYS),
    )
    baseline = readiness_baseline(
        [dict(r) for r in baseline_rows],
        oura_today.get("readiness_score") if oura_today else None,
    )

    oura_range = range_context(request, "compare-metrics")
    since = range_start(oura_range["range_weeks"], date.today()).isoformat()
    daily_rows = await db.execute_fetchall(
        "SELECT * FROM wearable_daily WHERE source = 'oura' AND date >= ? ORDER BY date DESC", (since,)
    )
    daily_data = [dict(r) for r in daily_rows]
    has_daily = bool(daily_data) or bool(
        await db.execute_fetchall("SELECT 1 FROM wearable_daily WHERE source = 'oura' LIMIT 1")
    )
    trend_data = daily_data[::-1]
    trend_labels = [r["date"][5:] for r in trend_data]
    trend_hrv = [r.get("hrv_avg") for r in trend_data]
    trend_sleep = [r.get("sleep_score") for r in trend_data]
    trend_readiness = [r.get("readiness_score") for r in trend_data]
    trend_rhr = [r.get("resting_hr") for r in trend_data]

    return templates.TemplateResponse(
        request,
        "oura.html",
        {
            "request": request,
            "metrics": METRICS,
            "current_metric": metric,
            "metric_name": _(metric_info[1]),
            "metric_unit": metric_info[2],
            "labels": labels,
            "values": values,
            "data": data,
            "oura_connected": oura_connected,
            "oura_freshness": await oura_sync_freshness(db),
            **oura_range,
            "has_daily": has_daily,
            "current_job": current_job,
            "job_nonce": secrets.token_hex(16),
            "oura_today": oura_today,
            "baseline": baseline,
            "yesterday_fallback": yesterday_fallback,
            "daily_data": daily_data,
            "trend_labels": trend_labels,
            "trend_hrv": trend_hrv,
            "trend_sleep": trend_sleep,
            "trend_readiness": trend_readiness,
            "trend_rhr": trend_rhr,
        },
    )


@router.post("/oura/save")
async def save_oura(
    request: Request,
    month: str = Form(...),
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
    if not valid_month(month):
        return error_redirect(request, "/oura", _("Invalid Oura month."))
    db = get_user_db_from_request(request)
    await db.execute(
        """
        INSERT INTO wearable_monthly (month, source, sleep_score, readiness_score, activity_score, steps,
            sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg,
            cardiovascular_age, stress_low_min, stress_high_min, stress_rest_min, notes)
        VALUES (?, 'oura', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    return success_redirect(request, "/oura", _("Oura month saved."))


@router.post("/oura/delete")
async def delete_oura(request: Request, month: str = Form(...)):
    if not valid_month(month):
        return error_redirect(request, "/oura", _("Invalid Oura month."))
    db = get_user_db_from_request(request)
    cursor = await db.execute("DELETE FROM wearable_monthly WHERE source = 'oura' AND month = ?", (month,))
    if cursor.rowcount != 1:
        await db.rollback()
        return error_redirect(request, "/oura", _("Oura month not found."))
    await db.commit()
    return success_redirect(request, "/oura", _("Oura month deleted."))


@router.post("/oura/api-sync")
async def oura_api_sync(request: Request, job_nonce: str = Form(...)):
    from app.services.job_producers import OURA_SYNC_JOB_KIND, enqueue_oura_sync_job, manual_job_key

    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
    if not rows or rows[0]["status"] != "connected":
        return error_redirect(request, "/oura", _("Oura is not connected."))
    try:
        result = await enqueue_oura_sync_job(
            db,
            trigger="manual",
            days_back=30,
            idempotency_key=manual_job_key(OURA_SYNC_JOB_KIND, job_nonce),
        )
    except Exception:
        logger.exception("Oura API sync enqueue failed")
        return error_redirect(request, "/oura", _("Oura sync could not be queued. Try again."))
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)

    return success_redirect(
        request,
        f"/oura?job_id={result.job_id}",
        _("Oura sync queued."),
    )
