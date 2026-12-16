import logging

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app.feedback import error_redirect, success_redirect
from app.i18n import _
from app.routers.wearables import METRICS
from app.user_db import get_user_db_from_request

logger = logging.getLogger(__name__)


router = APIRouter()


@router.get("/oura")
@router.get("/oura/{metric}")
async def oura_moved(request: Request, metric: str = ""):
    """The Oura page became the wearables page; old bookmarks and links land there."""
    known = next((name for name, _label, _unit in METRICS if name == metric), None)
    path = f"/wearables/{known}" if known else "/wearables"
    query = request.url.query
    return RedirectResponse(f"{path}?{query}" if query else path, status_code=301)


@router.post("/oura/api-sync")
async def oura_api_sync(request: Request, job_nonce: str = Form(...)):
    from app.services.job_producers import OURA_SYNC_JOB_KIND, enqueue_oura_sync_job, manual_job_key

    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
    if not rows or rows[0]["status"] != "connected":
        return error_redirect(request, "/wearables", _("Oura is not connected."))
    try:
        result = await enqueue_oura_sync_job(
            db,
            trigger="manual",
            days_back=30,
            idempotency_key=manual_job_key(OURA_SYNC_JOB_KIND, job_nonce),
        )
    except Exception:
        logger.exception("Oura API sync enqueue failed")
        return error_redirect(request, "/wearables", _("Oura sync could not be queued. Try again."))
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)

    return success_redirect(
        request,
        f"/wearables?job_id={result.job_id}",
        _("Oura sync queued."),
    )
