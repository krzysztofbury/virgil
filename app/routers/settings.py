import asyncio
import contextlib
import csv
import dataclasses
import io
import json
import logging
import secrets
from datetime import UTC, date, datetime
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from app.config import BASE_URL
from app.db import get_feature_flags, get_setting, set_setting
from app.feedback import error_redirect, success_redirect
from app.i18n import N_, _, localized
from app.main import templates
from app.services.backup import backup_status
from app.services.encryption import decrypt, encrypt
from app.services.llm import REASONING_EFFORT_SETTING, REASONING_EFFORTS, resolve_reasoning_effort
from app.services.oura_api import (
    ensure_valid_token,
    exchange_code,
    get_oura_auth_url,
)
from app.user_db import get_user_db_from_request

logger = logging.getLogger(__name__)

router = APIRouter()

SETTINGS_TABS = ["general", "ai", "configuration", "integrations", "data", "security", "users", "server"]
# Why: the instance's own settings are for admins only (#179); these tabs were the admin panel.
ADMIN_TABS = frozenset({"users", "server"})
# Why: old links to merged tabs still land somewhere useful.
_TAB_ALIASES = {"automation": "data"}


@router.post("/api/settings/theme")
async def save_theme(request: Request):
    data = await request.json()
    theme = data.get("theme", "dark")
    if theme not in ("dark", "light"):
        theme = "dark"
    db = get_user_db_from_request(request)
    await set_setting(db, "theme", theme)
    return Response("ok")


def _identity_proof(user: dict) -> dict:
    """What a form that needs the person to confirm it is them can ask for."""
    return {"mfa_enabled": bool(user.get("totp_enabled")), "has_password": bool(user.get("password_hash"))}


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, tab: str = Query("general"), job_id: int | None = Query(None, ge=1)):
    return await render_settings(request, tab, job_id)


def _is_admin(request: Request) -> bool:
    return getattr(request.state, "user", {}).get("role") == "admin"


def _may_open(request: Request, tab: str) -> bool:
    """Users is for every admin; Server only for the operator's own (VIRGIL_ADMIN_EMAILS)."""
    if tab not in ADMIN_TABS:
        return True
    if tab == "server":
        from app.routers.admin import is_operator

        return is_operator(getattr(request.state, "user", None))
    return _is_admin(request)


async def render_settings(request: Request, tab: str, job_id: int | None = None, **extra):
    """One settings tab. `extra` carries what a form shows once, such as a new invite link."""
    tab = _TAB_ALIASES.get(tab, tab)
    if tab not in SETTINGS_TABS:
        tab = "general"
    if not _may_open(request, tab):
        raise HTTPException(status_code=403, detail="Admin access required")

    db = get_user_db_from_request(request)

    context: dict = {
        "request": request,
        "active_tab": tab,
        "tabs": [t for t in SETTINGS_TABS if _may_open(request, t)],
        "job_nonce": secrets.token_hex(16),
        **extra,
    }

    from app.routers.jobs import current_job_view

    if tab != "data":
        context["current_job"] = await current_job_view(db, job_id)

    if tab == "general":
        context.update(_feedback_context())
        context["feature_flags"] = await get_feature_flags(db)
        context["freedom_choices"] = await _freedom_choices(db)
        context["freedom_on_dashboard"] = await get_setting(db, "freedom_on_dashboard", "1") == "1"

    elif tab == "ai":
        providers = await db.execute_fetchall("SELECT * FROM llm_providers ORDER BY created_at DESC")
        providers = [dict(row) for row in providers]
        for p in providers:
            try:
                plain = decrypt(p["api_key_enc"])
                p["api_key_masked"] = f"{plain[:4]}...{plain[-4:]}" if len(plain) > 8 else "****"
            except Exception:
                p["api_key_masked"] = "(encrypted)"
        context["llm_providers"] = providers
        from app.services.llm import may_use_server_key

        context["server_llm"] = await may_use_server_key(db)
        context["reasoning_efforts"] = list(REASONING_EFFORTS)
        context["reasoning_effort"] = await resolve_reasoning_effort(db)
        context["briefing_enabled"] = await get_setting(db, "briefing_enabled", "0") == "1"
        from app.central_db import API_SCOPES, list_api_tokens

        user = getattr(request.state, "user", {})
        context["api_tokens"] = await list_api_tokens(user["id"])
        context["api_scopes"] = API_SCOPES
        context.update(_identity_proof(user))

    elif tab == "configuration":
        from app.library_validation import LIBRARY_SECTIONS
        from app.services.training_schedule import (
            DEFAULT_DAYS,
            DEFAULT_SWIM,
            SETTING_DAYS,
            SETTING_SWIM,
            normalize_days,
        )

        # Why: one batched tags query rather than one per row, as in api.py's _tags_by_library_id.
        lib_rows = await db.execute_fetchall("SELECT * FROM exercise_library ORDER BY section, display_order, name")
        tag_rows = await db.execute_fetchall("SELECT library_id, tag FROM exercise_library_tags ORDER BY tag")
        tags_by_id: dict[int, list[str]] = {}
        for tr in tag_rows:
            tags_by_id.setdefault(tr["library_id"], []).append(tr["tag"])

        library_by_section: dict[str, list[dict]] = {s: [] for s in LIBRARY_SECTIONS}
        for r in lib_rows:
            entry = dict(r)
            entry["tags"] = tags_by_id.get(entry["id"], [])
            library_by_section.setdefault(entry["section"], []).append(entry)
        context["library_by_section"] = library_by_section
        context["section_order"] = list(LIBRARY_SECTIONS)
        context["training_days"] = await get_setting(db, SETTING_DAYS, DEFAULT_DAYS)
        context["training_day_keys"] = normalize_days(context["training_days"])
        context["training_swim_per_week"] = await get_setting(db, SETTING_SWIM, DEFAULT_SWIM)
        context["library_all_tags"] = sorted({tr["tag"] for tr in tag_rows})

    elif tab == "integrations":
        from app.central_db import get_subscription_registration
        from app.services.wearable_source import (
            SOURCE_NAMES,
            effective_primary_source,
            has_several_sources,
            primary_source,
        )

        # Why: with one device there is nothing to choose, so the page stays as it was.
        if await primary_source(db) or await has_several_sources(db):
            context["wearable_sources"] = list(SOURCE_NAMES.items())
            context["wearable_primary"] = await effective_primary_source(db)

        oura_row = await db.execute_fetchall("SELECT * FROM integrations WHERE provider = 'oura'")
        context["oura_integration"] = dict(oura_row[0]) if oura_row else None
        oura_sync_enabled = await get_setting(db, "oura_sync_enabled", "0")
        context["oura_sync_enabled"] = oura_sync_enabled == "1"
        context["oura_sync_interval_hours"] = await get_setting(db, "oura_sync_interval_hours", "6")
        registration = await get_subscription_registration(request.state.user["id"], "oura")
        context["webhook_registration"] = registration
        context["webhook_enabled"] = registration is not None
        context["webhook_url"] = registration["endpoint"] if registration else ""
        # Why: Oura's application form asks for this URI, and connecting fails without it.
        context["oura_redirect_uri"] = f"{BASE_URL}/settings/oura/callback"
        from app.services.garmin import has_pending_sign_in

        garmin_row = await db.execute_fetchall(
            "SELECT status, last_sync_at FROM integrations WHERE provider = 'garmin'"
        )
        context["garmin_integration"] = dict(garmin_row[0]) if garmin_row else None
        context["garmin_last_synced"] = _local_minute_of(garmin_row[0]["last_sync_at"]) if garmin_row else None
        context["garmin_needs_code"] = has_pending_sign_in(request.state.user["id"])
        context["garmin_waits_until"] = await _garmin_waits_until(db)

    elif tab == "data":
        from app.routers.jobs import build_job_view
        from app.services.jobs import list_recent_job_statuses

        context["backup_enabled"] = await get_setting(db, "backup_enabled", "1") == "1"
        context["backup_interval_hours"] = await get_setting(db, "backup_interval_hours", "24")
        context["backup_max_copies"] = await get_setting(db, "backup_max_copies", "7")
        # Why: the reset at the bottom deletes these backups, so it says what is lost.
        context["backup_status"] = await backup_status(db)
        user = getattr(request.state, "user", None) or {}
        if user.get("role") == "admin":
            from app.services.offsite import offsite_status

            # Why: the whole instance's copies are an operator's concern, not each account's.
            context["offsite"] = await asyncio.to_thread(offsite_status)
        context["recent_jobs"] = [build_job_view(row) for row in await list_recent_job_statuses(db)]
        context.update(_identity_proof(user))

    elif tab == "security":
        # Why: MFA status lives in the central users table, not the per-user database.
        user = getattr(request.state, "user", {})
        context.update(_identity_proof(user))
        from app.services.mailer import mail_enabled

        context["mail_on"] = mail_enabled()
        if context["mfa_enabled"]:
            from app.central_db import count_recovery_codes

            context["recovery_codes_left"] = await count_recovery_codes(user["id"])

    elif tab == "users":
        from app.routers.admin import users_context

        context.update(await users_context())

    elif tab == "server":
        from app.routers.admin import server_context

        context.update(await server_context())

    response = templates.TemplateResponse(request, "settings.html", context)
    if tab in ADMIN_TABS:
        response.headers["Cache-Control"] = "no-store"
    return response


FEEDBACK_KINDS = {"bug": N_("Something does not work"), "idea": N_("A feature idea"), "other": N_("Something else")}
FEEDBACK_MAX_LENGTH = 4000
FEEDBACK_PER_HOUR = 5
# Why: one process (app/__main__.py) holds this, and nothing about a message outlives the count.
_feedback_sent: dict[str, list[float]] = {}


def _feedback_context() -> dict:
    """The form when mail can reach the contact address, else just the address."""
    from markupsafe import Markup

    from app.server_settings import current
    from app.services.mailer import mail_enabled

    contact = current.CONTACT_EMAIL
    mode = ("form" if mail_enabled() else "address") if contact else ""
    # Why: Markup.format escapes the address, so the link is the only markup.
    link = Markup('<a href="mailto:{0}">{0}</a>').format(contact)
    return {"feedback_mode": mode, "contact_link": link, "feedback_kinds": FEEDBACK_KINDS}


@router.post("/feedback")
async def send_feedback(request: Request, kind: str = Form(""), message: str = Form(""), page: str = Form("")):
    """Email one message to the instance's contact address, the sender as Reply-To.

    The message is not stored: it exists only in the email."""
    import time

    from app.server_settings import current
    from app.services import mailer

    back = "/settings#feedback"
    if _feedback_context()["feedback_mode"] != "form":
        return error_redirect(request, back, _("Sending feedback is not set up on this server."))
    message = message.strip()
    page = page.strip()
    if kind not in FEEDBACK_KINDS:
        return error_redirect(request, back, _("Choose what the message is about."))
    if not message:
        return error_redirect(request, back, _("Write a message first."))
    if len(message) > FEEDBACK_MAX_LENGTH:
        return error_redirect(request, back, _("Keep it under {count} characters.").format(count=FEEDBACK_MAX_LENGTH))
    if page and (not page.startswith("/") or page.startswith("//") or len(page) > 300):
        return error_redirect(request, back, _("The page must be an address in Virgil, such as /training."))
    user = request.state.user
    now = time.monotonic()
    recent = [moment for moment in _feedback_sent.get(user["id"], []) if now - moment < 3600]
    if len(recent) >= FEEDBACK_PER_HOUR:
        return error_redirect(request, back, _("That is enough for this hour. Try again later."))
    _feedback_sent[user["id"]] = [*recent, now]
    mail = mailer.render_mail(
        "feedback",
        "en",
        to=current.CONTACT_EMAIL,
        kind=kind,
        kind_label=FEEDBACK_KINDS[kind],
        message=message,
        page=page,
        sender=user["email"],
        name=user.get("display_name") or "",
    )
    mailer.schedule(dataclasses.replace(mail, reply_to=user["email"]))
    return success_redirect(request, back, _("Sent. Thank you."))


_TOKEN_EXPIRY_DAYS = {"30": 30, "90": 90, "365": 365, "never": None}


@router.post("/settings/tokens", response_class=HTMLResponse)
async def create_token(
    request: Request,
    name: str = Form(""),
    expires: str = Form("90"),
    scope: list[str] = Form([]),
    password: str = Form(""),
    totp_code: str = Form(""),
):
    """Shows the secret once, on this response; only its hash is stored.

    A token outlives the session and a later password change, so a session
    alone, say on a laptop left open, must not be enough to mint one."""
    from app.central_db import API_SCOPES, create_api_token, record_auth_event
    from app.rate_limit import client_ip
    from app.routers.auth import confirm_identity

    user = request.state.user
    problem = await confirm_identity(request, user, password, totp_code)
    if problem:
        return error_redirect(request, "/settings?tab=ai#tokens", problem + " " + _("No token was created."))
    name = name.strip()
    if not name:
        return error_redirect(
            request, "/settings?tab=ai#tokens", _("Give the token a name, such as the tool it is for.")
        )
    if expires not in _TOKEN_EXPIRY_DAYS:
        return error_redirect(request, "/settings?tab=ai#tokens", _("Choose when the token expires."))
    scopes = [s for s in API_SCOPES if s in scope]
    if not scopes:
        return error_redirect(request, "/settings?tab=ai#tokens", _("Choose at least one scope."))
    secret = await create_api_token(user["id"], name, scopes, _TOKEN_EXPIRY_DAYS[expires])
    await record_auth_event(
        "token_create", user_id=user["id"], ip=client_ip(request), detail=f"{name[:60]}: {' '.join(scopes)}"
    )
    response = templates.TemplateResponse(
        request,
        "settings_token_created.html",
        {"request": request, "secret": secret, "name": name, "scopes": scopes, "base_url": BASE_URL},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/settings/tokens/{token_id}/revoke")
async def revoke_token(request: Request, token_id: str):
    from app.central_db import record_auth_event, revoke_api_token
    from app.rate_limit import client_ip

    user = request.state.user
    if not await revoke_api_token(user["id"], token_id):
        return error_redirect(request, "/settings?tab=ai#tokens", _("That token was already revoked."))
    await record_auth_event("token_revoke", user_id=user["id"], ip=client_ip(request))
    return success_redirect(request, "/settings?tab=ai#tokens", _("Token revoked. It stops working now."))


# Why: see docs/adr/0030-exercise-library-writes-share-one-validator.md


@router.post("/settings/library/add")
async def library_add(
    request: Request,
    name: str = Form(...),
    section: str = Form("Core"),
    sets: str = Form(""),
    reps: str = Form(""),
    notes: str = Form(""),
    metric: str = Form("reps"),
    tags: str = Form(""),
):
    from app.library_validation import LibraryWriteError
    from app.services.library import write_library

    try:
        sets_val = int(sets) if sets.strip() else None
    except ValueError:
        return error_redirect(request, "/settings?tab=configuration", _("Sets must be a whole number."))
    try:
        await write_library(
            get_user_db_from_request(request),
            op="create",
            tags=tags,
            fields={"name": name, "section": section, "sets": sets_val, "reps": reps, "notes": notes, "metric": metric},
        )
    except LibraryWriteError as exc:
        return error_redirect(request, "/settings?tab=configuration", localized(exc))
    return success_redirect(request, "/settings?tab=configuration", _("Exercise added to the library."))


@router.post("/settings/library/update")
async def library_update(
    request: Request,
    entry_id: int = Form(...),
    name: str | None = Form(None),
    section: str | None = Form(None),
    sets: str | None = Form(None),
    reps: str | None = Form(None),
    notes: str | None = Form(None),
    metric: str | None = Form(None),
    tags: str | None = Form(None),
):
    from app.library_validation import LibraryWriteError
    from app.services.library import write_library

    # Why: FastAPI drops empty optional form strings, but the write contract keeps absent apart from blank.
    form = await request.form()
    if "tags" in form and form["tags"] == "":
        tags = ""
    fields = {
        key: value
        for key, value in {
            "name": name,
            "section": section,
            "reps": reps,
            "notes": notes,
            "metric": metric,
        }.items()
        if value is not None
    }
    for key in ("name", "section", "reps", "notes", "metric"):
        if key in form and form[key] == "":
            fields[key] = ""
    if "sets" in form and form["sets"] == "":
        sets = ""
    if sets is not None:
        try:
            fields["sets"] = int(sets) if sets.strip() else None
        except ValueError:
            return error_redirect(request, "/settings?tab=configuration", _("Sets must be a whole number."))
    try:
        result = await write_library(
            get_user_db_from_request(request), op="update", entry_id=entry_id, fields=fields, tags=tags
        )
    except LibraryWriteError as exc:
        return error_redirect(request, "/settings?tab=configuration", localized(exc))
    if not result["updated"]:
        return error_redirect(request, "/settings?tab=configuration", _("No library changes were submitted."))
    return success_redirect(request, "/settings?tab=configuration", _("Library entry updated."))


@router.post("/settings/library/delete")
async def library_delete(request: Request, entry_id: int = Form(...)):
    from app.library_validation import LibraryWriteError
    from app.services.library import write_library

    try:
        await write_library(get_user_db_from_request(request), op="delete", entry_id=entry_id)
    except LibraryWriteError as exc:
        return error_redirect(request, "/settings?tab=configuration", localized(exc))
    return success_redirect(request, "/settings?tab=configuration", _("Exercise deleted from the library."))


@router.post("/settings/library/archive")
async def library_archive(request: Request, entry_id: int = Form(...), archived: int = Form(1)):
    from app.library_validation import LibraryWriteError
    from app.services.library import write_library

    try:
        await write_library(
            get_user_db_from_request(request), op="archive", entry_id=entry_id, fields={"archived": archived}
        )
    except LibraryWriteError as exc:
        return error_redirect(request, "/settings?tab=configuration", localized(exc))
    message = _("Exercise hidden.") if archived else _("Exercise shown again.")
    return success_redirect(request, "/settings?tab=configuration", message)


@router.post("/settings/training-schedule")
async def save_training_schedule(request: Request):
    """Persist the weekly schedule the A.N.D.Y. planner reads.

    Both values are normalised before storage rather than on read, so whatever
    reaches app_settings is already the canonical form and the planner cannot be
    handed a half-parsed day list.
    """
    from app.services.training_schedule import (
        SETTING_DAYS,
        SETTING_SWIM,
        SWIM_PER_WEEK_MAX,
        normalize_days,
    )
    from app.validation import truncate

    def reject(message: str) -> Response:
        return error_redirect(request, "/settings?tab=configuration", message)

    form = await request.form()
    db = get_user_db_from_request(request)

    # Why: see docs/adr/0031-training-schedule-form-validates-before-writing.md
    if "training_day_chips" in form:
        raw_days = ",".join(str(day) for day in form.getlist("training_day"))
    else:
        raw_days = truncate(str(form.get("training_days", "")), 100)
    days = normalize_days(raw_days)
    if raw_days.strip() and not days:
        return reject("No day recognised - use mon,tue,wed,thu,fri,sat,sun")

    # Why: int(), not str.isdigit(), which accepts '²' and over-long digit strings that int() rejects.
    raw_swim = truncate(str(form.get("training_swim_per_week", "")).strip(), 100)
    if raw_swim:
        try:
            swim = int(raw_swim)
        except ValueError:
            return reject(f"Swim sessions must be a whole number from 0 to {SWIM_PER_WEEK_MAX}")
        if not 0 <= swim <= SWIM_PER_WEEK_MAX:
            return reject(f"Swim sessions must be a whole number from 0 to {SWIM_PER_WEEK_MAX}")
    else:
        swim = 0

    await set_setting(db, SETTING_DAYS, ",".join(days))
    await set_setting(db, SETTING_SWIM, str(swim))

    return success_redirect(request, "/settings?tab=configuration", _("Training schedule saved."))


@router.post("/settings/automation")
async def save_automation(request: Request):
    """Backups, Oura sync and the briefing, each saved from the card on its own tab.

    An unchecked box sends nothing, so each card marks itself with a `*_shown`
    field and only the groups it shows are written. A form with no marker (a
    page cached from before the cards were split) still saves all three.
    """
    from math import isfinite

    form = await request.form()
    db = get_user_db_from_request(request)
    groups = [g for g in ("backup", "oura_sync", "briefing") if form.get(f"{g}_shown")]
    shown = set(groups) or {"backup", "oura_sync", "briefing"}
    back = {"backup": "/settings?tab=data", "oura_sync": "/settings?tab=integrations", "briefing": "/settings?tab=ai"}
    redirect_path = back[groups[0]] if len(groups) == 1 else "/settings?tab=data"

    # Why: each set_setting() commits on its own, so every value is validated before the first.
    values: dict[str, str] = {}
    if "backup" in shown:
        try:
            backup_interval = float(form.get("backup_interval_hours", "24"))
        except TypeError, ValueError:
            backup_interval = float("nan")
        if not isfinite(backup_interval) or not 1 <= backup_interval <= 168:
            return error_redirect(request, redirect_path, _("Backup interval must be a number from 1 to 168."))
        try:
            backup_max = int(form.get("backup_max_copies", "7"))
        except TypeError, ValueError:
            backup_max = 0
        if not 1 <= backup_max <= 100:
            return error_redirect(request, redirect_path, _("Backup copies must be a whole number from 1 to 100."))
        values["backup_enabled"] = "1" if form.get("backup_enabled") else "0"
        values["backup_interval_hours"] = str(backup_interval)
        values["backup_max_copies"] = str(backup_max)

    if "oura_sync" in shown:
        try:
            oura_interval = float(form.get("oura_sync_interval_hours", "6"))
        except TypeError, ValueError:
            oura_interval = float("nan")
        if not isfinite(oura_interval) or not 1 <= oura_interval <= 168:
            return error_redirect(request, redirect_path, _("Oura sync interval must be a number from 1 to 168."))
        values["oura_sync_enabled"] = "1" if form.get("oura_sync_enabled") else "0"
        values["oura_sync_interval_hours"] = str(oura_interval)

    if "briefing" in shown:
        values["briefing_enabled"] = "1" if form.get("briefing_enabled") else "0"

    for key, value in values.items():
        await set_setting(db, key, value)

    messages = {
        "backup": _("Backup settings saved."),
        "oura_sync": _("Oura sync settings saved."),
        "briefing": _("Morning briefing turned on.")
        if values.get("briefing_enabled") == "1"
        else _("Morning briefing turned off."),
    }
    message = messages[groups[0]] if len(groups) == 1 else _("Automation settings saved.")
    return success_redirect(request, redirect_path, message)


async def _freedom_choices(db) -> list[dict]:
    """The Freedom checklist: the catalog, then the person's own habits."""
    from app.services.habits import PRESETS, PRESETS_BY_SLUG, list_habits

    stored = {h["slug"]: h for h in await list_habits(db, tracked_only=False)}
    choices = [
        {"slug": p["slug"], "name": p["name"], "tracked": bool(stored.get(p["slug"], {}).get("tracked"))}
        for p in PRESETS
    ]
    choices += [
        {"slug": h["slug"], "name": h["name"], "tracked": bool(h["tracked"])}
        for h in stored.values()
        if h["slug"] not in PRESETS_BY_SLUG
    ]
    return choices


@router.post("/settings/features")
async def save_features(request: Request):
    from app.services.habits import HabitError, add_custom, sync_tracked

    form = await request.form()
    db = get_user_db_from_request(request)
    # Why: a not-yet-seeded flag in the form must still save, not drop out of an empty loop.
    known = set(await get_feature_flags(db))
    known |= {k.removeprefix("feature_") for k in form if k.startswith("feature_")}
    for flag_name in known:
        key = f"feature_{flag_name}"
        await set_setting(db, key, "1" if form.get(key) else "0")

    # Why: switching Freedom off keeps the habit selection for when it comes back.
    if form.get("feature_freedom") and form.get("freedom_habits_shown"):
        # Why: an unchecked box sends nothing, so only a form that showed it may switch the block off.
        if form.get("freedom_dashboard_shown"):
            await set_setting(db, "freedom_on_dashboard", "1" if form.get("freedom_on_dashboard") else "0")
        await sync_tracked(db, set(form.getlist("habits")))
        custom = (form.get("custom_habit") or "").strip()
        if custom:
            try:
                await add_custom(db, custom)
            except HabitError as exc:
                return error_redirect(request, "/settings?tab=general", localized(exc))

    return success_redirect(request, "/settings?tab=general", _("Modules saved."))


@router.post("/settings/backup/now")
async def trigger_backup_now(request: Request, job_nonce: str = Form(...)):
    from app.services.job_producers import BACKUP_JOB_KIND, enqueue_backup_job, manual_job_key

    db = get_user_db_from_request(request)
    try:
        result = await enqueue_backup_job(
            db,
            trigger="manual",
            idempotency_key=manual_job_key(BACKUP_JOB_KIND, job_nonce),
        )
    except Exception:
        logger.exception("Manual backup enqueue failed")
        return error_redirect(request, "/settings?tab=data", _("Backup could not be queued. Try again."))
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)

    return success_redirect(
        request,
        f"/settings?tab=data&job_id={result.job_id}",
        _("Backup queued."),
    )


@router.post("/settings/export")
async def export_markdown_download(request: Request):
    """Download a readable markdown summary of the chosen period and sections, for
    reading or pasting into an LLM. Built on request; nothing is written to disk."""
    from fastapi.responses import Response

    from app.services.markdown_export import EXPORT_SCOPES, EXPORT_SECTIONS, export_markdown

    form = await request.form()
    scope = form.get("scope", "weekly")
    if scope not in EXPORT_SCOPES:
        return error_redirect(request, "/settings?tab=data", _("Choose a valid export scope."))
    sections = form.getlist("sections")
    if any(section not in EXPORT_SECTIONS for section in sections):
        return error_redirect(request, "/settings?tab=data", _("Choose only valid export sections."))
    if not sections:
        return error_redirect(request, "/settings?tab=data", _("Choose at least one export section."))
    content = await export_markdown(get_user_db_from_request(request), scope, sections=set(sections))
    filename = f"virgil-{scope}-{date.today().isoformat()}.md"
    return Response(
        content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/settings/backup")
async def download_backup(request: Request):
    """Download a consistent snapshot of the current user's database.

    Copies via sqlite3.backup() into a temp file so WAL contents are included —
    serving the live file directly would silently drop uncommitted -wal pages.
    """
    import asyncio
    import os
    import tempfile

    from starlette.background import BackgroundTask

    from app.services.backup import _do_backup, db_main_path

    db = get_user_db_from_request(request)
    try:
        src_path = await db_main_path(db)
        fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        await asyncio.to_thread(_do_backup, src_path, tmp_path)
    except Exception:
        logger.exception("Backup download failed")
        return RedirectResponse(f"/settings?tab=data&err={quote('Backup failed')}", status_code=303)
    return FileResponse(
        tmp_path,
        filename="virgil.db",
        media_type="application/octet-stream",
        background=BackgroundTask(os.unlink, tmp_path),
    )


@router.get("/settings/export/json")
async def export_json(request: Request):
    from app.services.data_transfer import export_document

    document = await export_document(get_user_db_from_request(request))
    content = await asyncio.to_thread(json.dumps, document, indent=1, ensure_ascii=False)
    filename = f"virgil-export-{document['exported_at'][:10]}.json"
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}", "Cache-Control": "no-store"},
    )


def _db_stem(request: Request) -> str:
    return request.state.user["db_filename"].removesuffix(".db")


@router.post("/settings/import")
async def import_upload(request: Request):
    """Check an uploaded JSON export without changing anything, then show what it would restore."""
    from starlette.datastructures import UploadFile

    from app.services.data_transfer import IMPORT_MAX_BYTES, ImportRefused, new_upload, stage_upload

    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return error_redirect(request, "/settings?tab=data", _("Choose a Virgil JSON export to restore."))
    stem = _db_stem(request)
    token, path = new_upload(stem)
    size = 0
    try:
        with path.open("wb") as handle:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > IMPORT_MAX_BYTES:
                    raise ImportRefused(
                        N_("The file is larger than {size} MB."), size=IMPORT_MAX_BYTES // (1024 * 1024)
                    )
                await asyncio.to_thread(handle.write, chunk)
        await stage_upload(stem, token)
    except ImportRefused as refused:
        path.unlink(missing_ok=True)
        return error_redirect(request, "/settings?tab=data", localized(refused))
    except Exception:
        path.unlink(missing_ok=True)
        logger.exception("Import check failed")
        return error_redirect(request, "/settings?tab=data", _("The file could not be checked. Nothing was changed."))
    return success_redirect(request, f"/settings/import/{token}", _("File checked. Nothing has changed yet."))


@router.get("/settings/import/{token}", response_class=HTMLResponse)
async def import_review(request: Request, token: str):
    from app.migrations.runner import latest_version
    from app.services.data_transfer import DATA_TABLES, ImportRefused, current_counts, staged_report, table_label

    try:
        report = staged_report(_db_stem(request), token)
    except ImportRefused:
        report = None
    if report is None:
        return error_redirect(request, "/settings?tab=data", _("That import has expired. Upload the file again."))
    current = await current_counts(get_user_db_from_request(request))
    rows = [
        {"label": table_label(table), "current": current.get(table, 0), "incoming": report["counts"].get(table, 0)}
        for table in DATA_TABLES
        if current.get(table) or report["counts"].get(table)
    ]
    return templates.TemplateResponse(
        request,
        "settings_import.html",
        {"token": token, "report": report, "rows": rows, "latest_schema": latest_version()},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/settings/import/{token}/apply")
async def import_apply(request: Request, token: str):
    from app.central_db import user_lifecycle_operation
    from app.services.backup import snapshot_before_import
    from app.services.data_transfer import ImportRefused, apply_staged, staged_report

    stem = _db_stem(request)
    try:
        if staged_report(stem, token) is None:
            raise ImportRefused(_("That import has expired. Upload the file again."))
    except ImportRefused as refused:
        return error_redirect(request, "/settings?tab=data", localized(refused))
    db = get_user_db_from_request(request)
    async with user_lifecycle_operation(request.state.user["id"], "data-import") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(request, "/settings?tab=data", _("Another account operation is already in progress."))
        try:
            await snapshot_before_import(db)
        except Exception:
            logger.exception("Pre-import snapshot failed")
            return error_redirect(
                request,
                "/settings?tab=data",
                _("No copy of your current data could be saved, so nothing was imported."),
            )
        try:
            await apply_staged(db, stem, token)
        except ImportRefused as refused:
            return error_redirect(request, "/settings?tab=data", localized(refused))
        except Exception:
            # Why: the import rolled back and the checked file stays, so a retry needs no upload.
            logger.exception("Import apply failed")
            return error_redirect(
                request,
                f"/settings/import/{token}",
                _("The restore did not finish and nothing was changed. Try again."),
            )
    logger.info("JSON import applied for user %s", request.state.user["id"])
    return success_redirect(request, "/settings?tab=data", _("Data restored from the export."))


@router.post("/settings/import/{token}/cancel")
async def import_cancel(request: Request, token: str):
    from app.services.data_transfer import ImportRefused, discard

    with contextlib.suppress(ImportRefused):
        discard(_db_stem(request), token)
    return success_redirect(request, "/settings?tab=data", _("Import cancelled. Nothing was changed."))


@router.get("/settings/export/csv")
async def export_csv(request: Request):
    from app.services.data_transfer import DATA_TABLES

    db = get_user_db_from_request(request)
    output = io.StringIO()
    for table in DATA_TABLES:
        try:
            rows = await db.execute_fetchall(f"SELECT * FROM {table}")  # noqa: S608
        except Exception:  # Why: a table missing in this user's schema still lets the rest export
            logger.exception("Export: table %s unreadable, skipping", table)
            continue
        if not rows:
            continue
        dicts = [dict(r) for r in rows]
        output.write(f"### {table}\n")
        writer = csv.DictWriter(output, fieldnames=dicts[0].keys())
        writer.writeheader()
        writer.writerows(dicts)
        output.write("\n")
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=virgil-export.csv"},
    )


@router.post("/settings/llm/add")
async def add_llm_provider(
    request: Request,
    provider: str = Form(...),
    api_key: str = Form(...),
    model: str = Form(...),
):
    from app.validation import truncate

    db = get_user_db_from_request(request)
    # Why: provider and model go to LiteLLM as stored, so they are only trimmed and bounded.
    provider = truncate(provider.strip(), 50)
    model = truncate(model.strip(), 200)
    if not provider or not model or not api_key.strip():
        return error_redirect(request, "/settings?tab=ai", _("Provider, model, and API key are required."))
    await db.execute(
        "INSERT INTO llm_providers (provider, api_key_enc, model, is_active) VALUES (?, ?, ?, 0)",
        (provider, encrypt(api_key), model),
    )
    await db.commit()
    return success_redirect(request, "/settings?tab=ai", _("AI key added."))


@router.post("/settings/llm/activate")
async def activate_llm_provider(request: Request, provider_id: int = Form(...)):
    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT id FROM llm_providers WHERE id = ?", (provider_id,))
    if not rows:
        return error_redirect(request, "/settings?tab=ai", _("That AI key no longer exists."))
    await db.execute("UPDATE llm_providers SET is_active = 0")
    cursor = await db.execute("UPDATE llm_providers SET is_active = 1 WHERE id = ?", (provider_id,))
    if cursor.rowcount != 1:
        await db.rollback()
        return error_redirect(request, "/settings?tab=ai", _("That AI key could not be put in use."))
    await db.commit()
    return success_redirect(request, "/settings?tab=ai", _("AI key in use."))


@router.post("/settings/llm/reasoning")
async def save_llm_reasoning(request: Request, reasoning_effort: str = Form(...)):
    if reasoning_effort not in REASONING_EFFORTS:
        return error_redirect(request, "/settings?tab=ai", _("Choose one of the listed thinking levels."))
    db = get_user_db_from_request(request)
    await set_setting(db, REASONING_EFFORT_SETTING, reasoning_effort)
    return success_redirect(request, "/settings?tab=ai", _("Thinking level saved."))


@router.post("/settings/wearables/primary")
async def save_wearable_primary(request: Request, primary_source: str = Form(...)):
    from app.services.wearable_source import PRIMARY_SOURCE_SETTING, SOURCE_NAMES

    if primary_source not in SOURCE_NAMES:
        return error_redirect(request, "/settings?tab=integrations", _("Choose one of the listed devices."))
    db = get_user_db_from_request(request)
    await set_setting(db, PRIMARY_SOURCE_SETTING, primary_source)
    return success_redirect(
        request, "/settings?tab=integrations", _("Main device: {name}.").format(name=SOURCE_NAMES[primary_source])
    )


@router.post("/settings/llm/delete")
async def delete_llm_provider(request: Request, provider_id: int = Form(...)):
    db = get_user_db_from_request(request)
    cursor = await db.execute("DELETE FROM llm_providers WHERE id = ?", (provider_id,))
    if cursor.rowcount != 1:
        await db.rollback()
        return error_redirect(request, "/settings?tab=ai", _("That AI key no longer exists."))
    await db.commit()
    return success_redirect(request, "/settings?tab=ai", _("AI key removed."))


@router.post("/settings/factory-reset")
async def factory_reset(request: Request, password: str = Form(""), totp_code: str = Form("")):
    """Wipe the current user's data and restart onboarding.

    The account (central registry row) and session are kept. The fresh database
    gets a NEW filename and the registry is repointed before the old file is
    deleted — recreating at the same path would race any connection still open
    on the old file (this request's own, or the scheduler mid-backup): SQLite
    unlinks `<path>-wal` by name on last close, which could destroy the new
    database's WAL. Oura webhook subscriptions are torn down first, while the
    credentials still exist to authorize the deletion.
    """
    import uuid

    from app.central_db import heartbeat_user_lifecycle, record_auth_event, update_user, user_lifecycle_operation
    from app.rate_limit import client_ip
    from app.services.backup import delete_user_backups
    from app.user_db import create_user_db, delete_user_db

    user = getattr(request.state, "user", None)
    if not user or not user.get("db_filename"):
        return error_redirect(request, "/login", _("Sign in again before resetting data."))
    # Why: a session left open on a shared screen must not be enough to wipe everything.
    from app.routers.auth import confirm_identity

    problem = await confirm_identity(request, user, password, totp_code)
    if problem:
        return error_redirect(request, "/settings?tab=data", problem + " " + _("Nothing was reset."))

    db = get_user_db_from_request(request)
    async with user_lifecycle_operation(user["id"], "factory-reset") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(request, "/settings?tab=data", _("Another account operation is already in progress."))
        if not await _disable_subscription_now(db, user["id"], "factory-reset"):
            return error_redirect(
                request,
                "/settings?tab=data",
                _("Factory reset stopped because remote subscriptions could not be removed. Try again later."),
            )
        if not await heartbeat_user_lifecycle(user["id"], lifecycle_claim):
            raise RuntimeError("Factory reset lifecycle lease was lost before database replacement")

        old_filename = user["db_filename"]
        new_filename = f"{uuid.uuid4()}.db"
        await create_user_db(new_filename)
        await update_user(user["id"], db_filename=new_filename)
        delete_user_db(old_filename)
        delete_user_backups(old_filename)

        logger.info("Factory reset completed for user %s", user["email"])
        await record_auth_event("factory_reset", user_id=user["id"], ip=client_ip(request))
        return success_redirect(request, "/onboarding", _("Factory reset completed. Start onboarding again."))


@router.post("/settings/oura/save")
async def save_oura_credentials(
    request: Request,
    client_id: str = Form(...),
    client_secret: str = Form(...),
):
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id or not client_secret:
        return error_redirect(
            request, "/settings?tab=integrations", _("Oura client ID and client secret are required.")
        )

    from app.central_db import get_subscription_registration, user_lifecycle_operation

    user_id = request.state.user["id"]
    async with user_lifecycle_operation(user_id, "oura-credentials") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(
                request, "/settings?tab=integrations", _("Another account operation is already in progress.")
            )
        if await get_subscription_registration(user_id, "oura"):
            return error_redirect(
                request,
                "/settings?tab=integrations",
                _("Turn off instant updates before changing the app credentials."),
            )

        db = get_user_db_from_request(request)
        await db.execute(
            """INSERT INTO integrations (provider, client_id, client_secret_enc, scopes, status)
            VALUES ('oura', ?, ?, ?, 'configured')
            ON CONFLICT(provider) DO UPDATE SET
                client_id=excluded.client_id, client_secret_enc=excluded.client_secret_enc,
                scopes=excluded.scopes, status='configured',
                access_token_enc='', refresh_token_enc='', token_expires_at=''""",
            (client_id, encrypt(client_secret), "daily heartrate session spo2 sleep workout"),
        )
        await db.commit()
        return success_redirect(request, "/settings?tab=integrations", _("Oura credentials saved."))


@router.get("/settings/oura/connect")
async def oura_connect(request: Request):
    db = get_user_db_from_request(request)
    row = await db.execute_fetchall("SELECT client_id FROM integrations WHERE provider = 'oura'")
    if not row:
        return RedirectResponse("/settings?tab=integrations", status_code=303)
    client_id = row[0]["client_id"]
    redirect_uri = f"{BASE_URL}/settings/oura/callback"
    state = secrets.token_urlsafe(32)
    auth_url = get_oura_auth_url(client_id, redirect_uri, state=state)
    response = RedirectResponse(auth_url, status_code=302)
    response.set_cookie(
        "oura_oauth_state",
        state,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=BASE_URL.startswith("https"),
    )
    return response


@router.get("/settings/oura/callback")
async def oura_callback(request: Request, code: str = Query(...), state: str = Query("")):
    expected_state = request.cookies.get("oura_oauth_state", "")
    if not state or not expected_state or state != expected_state:
        logger.warning("OAuth state mismatch — possible CSRF attempt")
        return RedirectResponse("/settings?tab=integrations", status_code=303)

    db = get_user_db_from_request(request)
    row = await db.execute_fetchall("SELECT * FROM integrations WHERE provider = 'oura'")
    if not row:
        return RedirectResponse("/settings?tab=integrations", status_code=303)
    integration = dict(row[0])
    client_id = integration["client_id"]
    client_secret = decrypt(integration["client_secret_enc"])
    redirect_uri = f"{BASE_URL}/settings/oura/callback"

    try:
        tokens = await exchange_code(client_id, client_secret, code, redirect_uri)
        access_token = tokens["access_token"]
        refresh_token = tokens.get("refresh_token", "")
        expires_in = tokens.get("expires_in", 86400)

        from datetime import datetime, timedelta

        expires_at = (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat()

        await db.execute(
            """UPDATE integrations SET access_token_enc = ?, refresh_token_enc = ?,
               token_expires_at = ?, status = 'connected',
               scopes = 'daily heartrate session spo2 sleep workout'
               WHERE provider = 'oura'""",
            (encrypt(access_token), encrypt(refresh_token), expires_at),
        )
        await db.commit()
    except Exception:
        logger.exception("Oura OAuth callback failed")
        await db.execute("UPDATE integrations SET status = 'error' WHERE provider = 'oura'")
        await db.commit()

    response = RedirectResponse("/settings?tab=integrations", status_code=303)
    response.delete_cookie("oura_oauth_state")
    return response


@router.post("/settings/oura/disconnect")
async def oura_disconnect(request: Request):
    from app.central_db import heartbeat_user_lifecycle, user_lifecycle_operation

    user_id = request.state.user["id"]
    async with user_lifecycle_operation(user_id, "oura-disconnect") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(
                request, "/settings?tab=integrations", _("Another account operation is already in progress.")
            )
        db = get_user_db_from_request(request)
        rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
        if not rows:
            return error_redirect(request, "/settings?tab=integrations", _("Oura integration is not configured."))
        if rows[0]["status"] != "connected":
            return error_redirect(request, "/settings?tab=integrations", _("Oura is not connected."))
        if not await _disable_subscription_now(db, user_id, "disconnect"):
            return error_redirect(
                request,
                "/settings?tab=integrations",
                _("Oura was not disconnected because remote subscriptions could not be removed."),
            )
        if not await heartbeat_user_lifecycle(user_id, lifecycle_claim):
            raise RuntimeError("Oura disconnect lifecycle lease was lost")

        cursor = await db.execute(
            """UPDATE integrations SET access_token_enc = '', refresh_token_enc = '',
               token_expires_at = '', status = 'configured' WHERE provider = 'oura'"""
        )
        if cursor.rowcount != 1:
            await db.rollback()
            return error_redirect(request, "/settings?tab=integrations", _("Oura was not disconnected."))
        await db.commit()
        return success_redirect(request, "/settings?tab=integrations", _("Oura disconnected."))


@router.post("/settings/oura/sync")
async def oura_sync(request: Request, job_nonce: str = Form(...)):
    from app.services.job_producers import OURA_SYNC_JOB_KIND, enqueue_oura_sync_job, manual_job_key

    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
    if not rows or rows[0]["status"] != "connected":
        return error_redirect(request, "/settings?tab=integrations", _("Oura is not connected."))
    try:
        result = await enqueue_oura_sync_job(
            db,
            trigger="manual",
            days_back=30,
            idempotency_key=manual_job_key(OURA_SYNC_JOB_KIND, job_nonce),
        )
    except Exception:
        logger.exception("Oura sync enqueue failed")
        return error_redirect(request, "/settings?tab=integrations", _("Oura sync could not be queued."))
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)

    return success_redirect(
        request,
        f"/settings?tab=integrations&job_id={result.job_id}",
        _("Oura sync queued."),
    )


async def _oura_client_credentials(db) -> tuple[str, str] | None:
    """(client_id, client_secret) for the user's Oura OAuth app, or None.

    Webhook subscription management authenticates with these app credentials
    (x-client-id / x-client-secret), not the user's Bearer token.
    """
    rows = await db.execute_fetchall("SELECT client_id, client_secret_enc FROM integrations WHERE provider = 'oura'")
    if not rows or not rows[0]["client_id"] or not rows[0]["client_secret_enc"]:
        return None
    return rows[0]["client_id"], decrypt(rows[0]["client_secret_enc"])


async def _disable_subscription_now(db, user_id: str, trigger: str) -> bool:
    from app.central_db import get_subscription_registration
    from app.services.subscriptions import disable_subscription, reconcile_subscription

    if not await get_subscription_registration(user_id, "oura"):
        return True
    await disable_subscription(user_id, "oura")
    try:
        result = await reconcile_subscription(
            user_id,
            "oura",
            db,
            worker_id=f"settings:{trigger}:{user_id}",
        )
    except Exception:
        logger.exception("Immediate Oura subscription disable failed")
        return False
    return result is not None and result.status == "disabled"


@router.post("/settings/oura/webhook/enable")
async def enable_oura_webhook(request: Request):
    from app.central_db import create_webhook_route, get_subscription_registration, user_lifecycle_operation
    from app.services.subscriptions import enable_subscription, reconcile_subscription

    db = get_user_db_from_request(request)
    user = request.state.user
    async with user_lifecycle_operation(user["id"], "oura-webhook-enable") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(
                request, "/settings?tab=integrations", _("Another account operation is already in progress.")
            )
        # Why: events sync only with a live token, though subscription management uses app credentials.
        token = await ensure_valid_token(db)
        creds = await _oura_client_credentials(db)
        if not token or not creds:
            return error_redirect(
                request, "/settings?tab=integrations", _("Connect Oura again before turning on instant updates.")
            )

        if await get_subscription_registration(user["id"], "oura"):
            return error_redirect(request, "/settings?tab=integrations", _("Instant updates are already on."))
        client_id, _client_secret = creds
        verification_token = secrets.token_urlsafe(32)
        webhook_id = await create_webhook_route(user["id"], "oura", lifecycle_claim=lifecycle_claim)
        callback_url = f"{BASE_URL.rstrip('/')}/api/oura/webhook/{webhook_id}"
        await enable_subscription(
            user["id"],
            "oura",
            callback_url,
            client_id,
            lifecycle_claim=lifecycle_claim,
        )
        await db.execute(
            "UPDATE integrations SET webhook_secret = ? WHERE provider = 'oura'",
            (encrypt(verification_token),),
        )
        await set_setting(db, "oura_webhook_id", webhook_id)

        try:
            result = await reconcile_subscription(
                user["id"],
                "oura",
                db,
                worker_id=f"settings:enable:{user['id']}",
            )
        except Exception:
            logger.exception("Immediate Oura subscription enable failed")
            return error_redirect(
                request,
                "/settings?tab=integrations",
                _("Instant updates are starting and will retry on their own."),
            )
        if result is None:
            return success_redirect(request, "/settings?tab=integrations", _("Instant updates are starting."))
        if result.status == "active":
            return success_redirect(request, "/settings?tab=integrations", _("Instant updates turned on."))
        return error_redirect(
            request, "/settings?tab=integrations", _("Instant updates are partly working and will retry on their own.")
        )


@router.post("/settings/oura/webhook/disable")
async def disable_oura_webhook(request: Request):
    db = get_user_db_from_request(request)
    user = request.state.user
    from app.central_db import get_subscription_registration, user_lifecycle_operation

    async with user_lifecycle_operation(user["id"], "oura-webhook-disable") as lifecycle_claim:
        if lifecycle_claim is None:
            return error_redirect(
                request, "/settings?tab=integrations", _("Another account operation is already in progress.")
            )
        if not await get_subscription_registration(user["id"], "oura"):
            return error_redirect(request, "/settings?tab=integrations", _("Instant updates are already off."))
        if await _disable_subscription_now(db, user["id"], "manual"):
            return success_redirect(request, "/settings?tab=integrations", _("Instant updates turned off."))
        return error_redirect(
            request,
            "/settings?tab=integrations",
            _("Instant updates are turning off and will retry on their own."),
        )


_GARMIN_TAB = "/settings?tab=integrations#garmin"


def _garmin_feedback(request: Request, outcome):
    from app.services.garmin import Outcome

    messages = {
        Outcome.CONNECTED: (True, _("Garmin connected.")),
        Outcome.NEEDS_CODE: (True, _("Garmin sent you a sign-in code. Enter it to finish connecting.")),
        Outcome.REFUSED: (False, _("Garmin did not accept that email and password.")),
        Outcome.WRONG_CODE: (False, _("Garmin did not accept that code. Check it and try again.")),
        Outcome.TOO_MANY_CODES: (False, _("Too many wrong codes. Sign in to Garmin again.")),
        Outcome.EXPIRED: (False, _("That Garmin sign-in expired. Sign in again.")),
        Outcome.THROTTLED: (False, _("Garmin is limiting sign-ins right now. Try again later.")),
        Outcome.LIMITED: (False, _("Too many Garmin sign-in attempts. Try again in 15 minutes.")),
        Outcome.UNAVAILABLE: (False, _("Garmin could not be reached. Try again later.")),
        Outcome.BUSY: (False, _("Another Garmin sign-in is still running. Try again in a minute.")),
        Outcome.CANCELLED: (True, _("Garmin sign-in cancelled.")),
    }
    ok, message = messages[outcome]
    return (success_redirect if ok else error_redirect)(request, _GARMIN_TAB, message)


async def _garmin_answer(request: Request, db, outcome):
    """Feedback for a sign-in step; a new connection also queues the first sync of the last 90 days."""
    from app.services.garmin import Outcome

    if outcome != Outcome.CONNECTED:
        return _garmin_feedback(request, outcome)
    from app.services.garmin_sync import BACKFILL_DAYS

    job_id = await _queue_garmin_sync(db, BACKFILL_DAYS, secrets.token_hex(16))
    if job_id is None:
        return error_redirect(
            request, _GARMIN_TAB, _("Garmin connected, but its first sync could not be queued. Use Sync now.")
        )
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)
    return success_redirect(
        request,
        f"/settings?tab=integrations&job_id={job_id}#garmin",
        _("Garmin connected. Your last 90 days are syncing."),
    )


def _local_minute(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def _local_minute_of(stored: str | None) -> str | None:
    if not stored:
        return None
    try:
        moment = datetime.fromisoformat(stored)
    except ValueError:
        return stored[:16].replace("T", " ")
    return _local_minute(moment if moment.tzinfo else moment.replace(tzinfo=UTC))


async def _garmin_waits_until(db) -> str | None:
    """When the hourly Garmin sync tries again, while the account is backing off."""
    from app.services.garmin_schedule import current_backoff

    backoff = await current_backoff(db)
    return _local_minute(backoff.retry_at) if backoff else None


async def _queue_garmin_sync(db, days_back: int, nonce: str) -> int | None:
    from app.services.job_producers import GARMIN_SYNC_JOB_KIND, enqueue_garmin_sync_job, manual_job_key

    try:
        result = await enqueue_garmin_sync_job(
            db, trigger="manual", days_back=days_back, idempotency_key=manual_job_key(GARMIN_SYNC_JOB_KIND, nonce)
        )
    except Exception:
        logger.exception("Garmin sync enqueue failed")
        return None
    return result.job_id


@router.post("/settings/garmin/connect")
async def garmin_connect(request: Request, email: str = Form(""), password: str = Form("")):
    from app.services.garmin import start_sign_in

    email = email.strip()
    if not email or not password:
        return error_redirect(request, _GARMIN_TAB, _("Enter your Garmin email and password."))
    db = get_user_db_from_request(request)
    outcome = await start_sign_in(db, request.state.user["id"], email, password)
    return await _garmin_answer(request, db, outcome)


@router.post("/settings/garmin/mfa")
async def garmin_mfa(request: Request, code: str = Form("")):
    from app.services.garmin import finish_sign_in

    code = "".join(code.split()).replace("-", "")
    if not code.isascii() or not code.isdigit() or not 4 <= len(code) <= 10:
        return error_redirect(request, _GARMIN_TAB, _("Enter the code from Garmin, digits only."))
    db = get_user_db_from_request(request)
    outcome = await finish_sign_in(db, request.state.user["id"], code)
    return await _garmin_answer(request, db, outcome)


@router.post("/settings/garmin/mfa/cancel")
async def garmin_mfa_cancel(request: Request):
    from app.services.garmin import forget_pending_sign_in

    forget_pending_sign_in(request.state.user["id"])
    return success_redirect(request, _GARMIN_TAB, _("Garmin sign-in cancelled."))


def _garmin_sync_page(request: Request, back: str, job_id: int | None = None) -> str:
    """Where Sync now answers: the wearables view it was pressed on, or Settings > Integrations."""
    if back != "wearables":
        return f"/settings?tab=integrations&job_id={job_id}#garmin" if job_id else _GARMIN_TAB
    from app.routers.wearables import PAGE, view_params

    params = {**view_params(request), **({"job_id": job_id} if job_id else {})}
    return f"{PAGE}?{urlencode(params)}" if params else PAGE


@router.post("/settings/garmin/sync")
async def garmin_sync(request: Request, job_nonce: str = Form(...), back: str = Form("")):
    from app.services.garmin_sync import ROUTINE_DAYS

    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'garmin'")
    if not rows or rows[0]["status"] != "connected":
        return error_redirect(request, _garmin_sync_page(request, back), _("Garmin is not connected."))
    job_id = await _queue_garmin_sync(db, ROUTINE_DAYS, job_nonce)
    if job_id is None:
        return error_redirect(request, _garmin_sync_page(request, back), _("Garmin sync could not be queued."))
    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)
    return success_redirect(request, _garmin_sync_page(request, back, job_id), _("Garmin sync queued."))


@router.post("/settings/garmin/disconnect")
async def garmin_disconnect(request: Request):
    from app.services.garmin import disconnect

    db = get_user_db_from_request(request)
    if not await disconnect(db, request.state.user["id"]):
        return error_redirect(request, _GARMIN_TAB, _("Garmin is not connected."))
    return success_redirect(request, _GARMIN_TAB, _("Garmin disconnected. Data already synced stays."))
