"""Session-scoped HTML status and explicit retry routes for durable jobs."""

import hashlib
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, Response

from app.feedback import error_redirect, feedback_headers, success_redirect
from app.i18n import N_, _, ngettext
from app.main import templates
from app.services.jobs import get_job_status, list_active_job_statuses, retry_job
from app.user_db import get_user_db_from_request

router = APIRouter(prefix="/api/jobs")

_NO_STORE = {"Cache-Control": "no-store"}
_ACTIVE_STATUSES = {"queued", "running"}
_RETRYABLE_STATUSES = {"failed", "needs_attention"}
_STATUS_LABELS = {
    "queued": N_("Queued"),
    "running": N_("Running"),
    "succeeded": N_("Completed"),
    "failed": N_("Failed"),
    "cancelled": N_("Cancelled"),
    "needs_attention": N_("Needs review"),
}
# Why: title-casing the kind reads as "Wod Parse"; these are the names the user knows the features by.
_KIND_LABELS = {
    "andy_generation": N_("A.N.D.Y. suggestions"),
    "backup": N_("Backup"),
    "experiment_summary": N_("Experiment week summary"),
    "garmin_sync": N_("Garmin sync"),
    "medical_import": N_("Medical record import"),
    "morning_briefing": N_("Morning briefing"),
    "onboarding_enrichment": N_("Onboarding AI extras"),
    "oura_sync": N_("Oura sync"),
    "wod_parse": N_("Training note analysis"),
}


def _kind_label(kind: str) -> str:
    return _(_KIND_LABELS[kind]) if kind in _KIND_LABELS else kind.replace("_", " ").title()


_STATUS_DESCRIPTIONS = {
    "queued": N_("Waiting for a worker."),
    "running": N_("Work is in progress."),
    "succeeded": N_("Completed successfully."),
    "failed": N_("The last attempt failed."),
    "cancelled": N_("This job was cancelled."),
    "needs_attention": N_("The previous attempt may have completed outside Virgil."),
}


def _skipped_results_note(row: dict[str, Any]) -> str:
    notes = []
    if future := row.get("skipped_future", 0):
        notes.append(
            ngettext(
                "Skipped {num} result dated after today.", "Skipped {num} results dated after today.", future
            ).format(num=future)
        )
    if undated := row.get("skipped_undated", 0):
        notes.append(
            ngettext(
                "Skipped {num} result without a valid date.", "Skipped {num} results without a valid date.", undated
            ).format(num=undated)
        )
    return " ".join(notes)


def build_job_view(row: dict[str, Any]) -> dict[str, Any]:
    status = row["status"]
    if status not in _STATUS_LABELS:
        raise ValueError(f"Unsupported job status: {status}")
    version_source = "\0".join(
        str(row.get(field, ""))
        for field in ("status", "attempts", "max_attempts", "last_error", "finished_at", "outcome")
    )
    version = hashlib.sha256(version_source.encode()).hexdigest()[:32]
    query = urlencode({"known_version": version})
    partial = row.get("outcome") == "partial"
    description = (
        _("Sync completed with partial data; existing data from failed sources was preserved.")
        if partial
        else _(_STATUS_DESCRIPTIONS[status])
    )
    if skipped := _skipped_results_note(row):
        description = f"{description} {skipped}"
    return {
        "id": row["id"],
        "kind": row["kind"],
        "kind_label": _kind_label(row["kind"]),
        "status": status,
        "status_label": _("Partial") if partial else _(_STATUS_LABELS[status]),
        "description": description,
        "notice": bool(skipped),
        "display_status": "partial" if partial else status,
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "last_error": row["last_error"] if status in _RETRYABLE_STATUSES else "",
        "created_at": row["created_at"],
        "version": version,
        "polling": status in _ACTIVE_STATUSES,
        "retryable": status in _RETRYABLE_STATUSES,
        "ambiguous": status == "needs_attention",
        "poll_url": f"/api/jobs/{row['id']}?{query}",
        "retry_url": f"/api/jobs/{row['id']}/retry",
    }


async def current_job_view(db, job_id: int | None) -> dict[str, Any] | None:
    """The tray's view of one job, or None when there is nothing to report.

    Every page that can enqueue work needs exactly this, and seven copies of it
    is seven places for the projection to drift.
    """
    if job_id is None:
        return None
    from app.services.jobs import get_job_status

    row = await get_job_status(db, job_id)
    return build_job_view(row) if row is not None else None


def wake_worker_for(request: Request) -> None:
    """Ask for the work just enqueued to start now, not at the next tick."""
    from app.services.job_worker import wake_worker

    user = getattr(request.state, "user", None)
    if not user:
        return
    wake_worker(user["id"], user["db_filename"])


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _render_job(request: Request, row: dict[str, Any], *, status_code: int = 200, headers=None) -> Response:
    response_headers = {**_NO_STORE, **(headers or {})}
    return templates.TemplateResponse(
        request,
        "partials/job_status.html",
        {"job": build_job_view(row)},
        status_code=status_code,
        headers=response_headers,
    )


def _not_found() -> HTMLResponse:
    return HTMLResponse(_("Job not found."), status_code=404, headers=_NO_STORE)


@router.get("/active", response_class=HTMLResponse)
async def active_jobs(request: Request):
    """Everything still running, plus the outcome of whatever this page started.

    The tray used to show only the job named in the URL, so a refresh or a click
    elsewhere lost sight of queued work entirely - which looks exactly like the
    job never being queued at all.
    """
    db = get_user_db_from_request(request)
    jobs = [build_job_view(row) for row in await list_active_job_statuses(db)]

    # Why: the job this page enqueued stays visible once settled, so its outcome does not vanish with the queue.
    named = request.query_params.get("job_id", "")
    named_job = next((job for job in jobs if str(job["id"]) == named), None)
    if named.isdigit() and named_job is None:
        row = await get_job_status(db, int(named))
        if row is not None:
            named_job = build_job_view(row)
            jobs.append(named_job)

    # Why: a plain success is announced once; keeping its id here resurrects the toast after dismissal.
    held = named_job is not None and (named_job["status"] != "succeeded" or named_job["notice"])
    tray_query = f"?job_id={named}" if held else ""

    return templates.TemplateResponse(
        request,
        "partials/job_notifications.html",
        {"jobs": jobs, "tray_query": tray_query},
        headers=_NO_STORE,
    )


@router.get("/{job_id}", response_class=HTMLResponse)
async def job_status(request: Request, job_id: int, known_version: str | None = Query(None, max_length=32)):
    if job_id < 1:
        return _not_found()
    db = get_user_db_from_request(request)
    row = await get_job_status(db, job_id)
    if row is None:
        return _not_found()
    if known_version == build_job_view(row)["version"]:
        return Response(status_code=204, headers=_NO_STORE)
    return _render_job(request, row)


@router.post("/{job_id}/retry", response_class=HTMLResponse)
async def retry_job_route(request: Request, job_id: int, confirm_ambiguous: str = Form("")):
    redirect_path = "/settings?tab=data"
    db = get_user_db_from_request(request)
    row = await get_job_status(db, job_id) if job_id >= 1 else None
    if row is None:
        if _is_htmx(request):
            return _not_found()
        return error_redirect(request, redirect_path, _("Job not found."))

    if row["status"] == "needs_attention" and confirm_ambiguous != "yes":
        message = _("Confirm that you checked the external service before retrying this job.")
        if _is_htmx(request):
            return _render_job(
                request,
                row,
                status_code=409,
                headers={**feedback_headers(message, kind="error"), "X-Feedback-Swap": "true"},
            )
        return error_redirect(request, redirect_path, message)

    if row["status"] not in _RETRYABLE_STATUSES or not await retry_job(db, job_id, row["status"], row["attempts"]):
        current = await get_job_status(db, job_id)
        message = _("This job is no longer available for retry.")
        if _is_htmx(request) and current is not None:
            return _render_job(
                request,
                current,
                status_code=409,
                headers={**feedback_headers(message, kind="error"), "X-Feedback-Swap": "true"},
            )
        return error_redirect(request, redirect_path, message)

    updated = await get_job_status(db, job_id)
    if updated is None:
        return _not_found()
    if _is_htmx(request):
        return _render_job(
            request,
            updated,
            headers=feedback_headers(_("Job queued for retry.")),
        )
    return success_redirect(request, redirect_path, _("Job queued for retry."))
