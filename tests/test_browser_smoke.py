"""The main pages in a real browser: what string checks on CSS and JS cannot see.

Seeds a throwaway instance with scripts/seed_demo.py, serves it on a free port
and drives Chromium through Playwright: each page loads without console errors
or horizontal overflow at desktop and phone width, a Daily change saves over
HTMX and a lost one is reported and kept as a draft, the notification tray and
its job cards behave, a navigation form carries no CSRF token, and the pages
with Alpine components or page scripts run under the Content-Security-Policy.

Needs a Chromium: `uv run --locked --extra dev playwright install chromium`, or
VIRGIL_TEST_BROWSER=/path/to/chromium. Without one the module is skipped
locally; CI installs one and sets VIRGIL_REQUIRE_BROWSER so it cannot skip.
"""

import itertools
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from screenshots import _wait_until_up  # noqa: E402
from seed_demo import DEMO_EMAIL, DEMO_PASSWORD  # noqa: E402

PAGES = {
    "dashboard": "/",
    "daily": "/daily",
    "training": "/training",
    "freedom": "/freedom",
    "finance": "/finance",
    "finance setup": "/finance/setup",
    "wearables": "/wearables",
}
# Why: under the CSP a refused script or expression shows only as a console error, so these pages are opened too.
CSP_PAGES = {
    "blood": "/bloodwork/all?marker=1",
    "goals": "/goals",
    "experiment": "/experiments/1",
    "new experiment": "/experiments/new",
    "settings": "/settings",
    "library": "/settings?tab=configuration",
}
WIDTHS = {"desktop": 1280, "phone": 390}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _launch(playwright):
    tried = []
    for executable in (os.environ.get("VIRGIL_TEST_BROWSER"), None, shutil.which("chromium")):
        if executable is None and tried:
            continue
        try:
            return playwright.chromium.launch(executable_path=executable)
        except playwright_api.Error as exc:
            tried.append(f"{executable or 'Playwright Chromium'}: {str(exc).splitlines()[0]}")
    reason = "No Chromium for the browser smoke test (" + "; ".join(tried) + ")"
    if os.environ.get("VIRGIL_REQUIRE_BROWSER"):
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    work = tmp_path_factory.mktemp("browser-instance")
    port = _free_port()
    env = {
        **os.environ,
        "VIRGIL_ENV": "local",
        "VIRGIL_CENTRAL_DB_PATH": str(work / "virgil-central.db"),
        "VIRGIL_BACKUP_DIR": str(work / "backups"),
        "VIRGIL_API_KEY": "",
        "VIRGIL_LANDING_PAGE": "true",
        "VIRGIL_CONTACT_EMAIL": "contact@example.com",
        # Why: mail is logged, so a test can open the link it carries.
        "VIRGIL_MAIL_BACKEND": "log",
        # Why: each browser context is its own client, as the suite exceeds one reader's per-minute rate limit.
        "VIRGIL_TRUST_CLOUDFLARE_HEADERS": "true",
        "VIRGIL_TRUSTED_PROXY_IPS": "127.0.0.1",
    }
    subprocess.run(  # noqa: S603
        [sys.executable, "scripts/seed_demo.py"], cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL
    )
    log_path = work / "server.log"
    log = log_path.open("wb")
    server = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait_until_up(port, server)
        with playwright_api.sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                base = f"http://127.0.0.1:{port}"
                yield browser, base, _sign_in(browser, base), log_path
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()


_clients = itertools.count(1)


def _new_context(browser, **options):
    client = {"CF-Connecting-IP": f"198.51.100.{next(_clients) % 250 + 1}"}
    return browser.new_context(extra_http_headers=client, **options)


def _signed_in(site, width):
    browser, base, session, _log = site
    phone = width < 600
    context = _new_context(
        browser, viewport={"width": width, "height": 844 if phone else 900}, is_mobile=phone, storage_state=session
    )
    page = context.new_page()
    problems: list[str] = []
    page.on("console", lambda message: message.type == "error" and problems.append(message.text))
    page.on("pageerror", lambda error: problems.append(str(error)))
    return context, page, problems, base


def _sign_in(browser, base):
    """One sign-in for the module, saved and reused by every context."""
    context = _new_context(browser)
    try:
        page = context.new_page()
        page.goto(f"{base}/login")
        page.fill("input[name=username]", DEMO_EMAIL)
        page.click("button[type=submit]")
        page.fill("input[name=password]", DEMO_PASSWORD)
        page.click("form[action='/login'] button[type=submit]")
        page.wait_for_url(lambda url: "/login" not in url)
        return context.storage_state()
    finally:
        context.close()


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_main_pages_load_cleanly(site, width):
    context, page, problems, base = _signed_in(site, width)
    try:
        for name, path in PAGES.items():
            problems.clear()
            page.goto(base + path)
            page.wait_for_load_state("networkidle")
            assert "/login" not in page.url, f"{name}: not signed in"
            assert page.locator("main").count() == 1, f"{name}: no page content"
            assert problems == [], f"{name}: console errors {problems}"
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 0, f"{name}: {overflow}px wider than the screen at {width}px"
            # Why: a card that hides its overflow clips a value instead of widening the page.
            clipped = page.evaluate(
                """() => [...document.querySelectorAll('.card, .stat-card')]
                    .filter(el => getComputedStyle(el).overflowX === 'hidden' && el.scrollWidth > el.clientWidth + 1)
                    .map(el => (el.querySelector('h3, .stat-label') || el).textContent.trim().slice(0, 40))"""
            )
            assert clipped == [], f"{name}: content clipped at {width}px in {clipped}"
    finally:
        context.close()


def test_the_life_radar_draws_filled_shapes(site):
    """Points alone can pass for a chart: the shapes are what a broken curve setting loses."""
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/")
        page.wait_for_load_state("networkidle")
        painted = page.evaluate(
            """() => {
                const canvas = document.getElementById('radarChart');
                const chart = Chart.getChart(canvas);
                chart.stop();
                chart.update('none');
                const { data } = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height);
                let count = 0;
                for (let i = 3; i < data.length; i += 4) if (data[i] > 40) count += 1;
                return count / (canvas.width * canvas.height);
            }"""
        )
        assert painted > 0.1, f"only {painted:.1%} of the radar is painted"
    finally:
        context.close()


def test_a_daily_change_saves_over_htmx_and_a_lost_one_is_reported(site):
    context, page, problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/daily")
        toggle = page.locator("#daily-form .toggle-btn").first
        state = page.locator(f"#{toggle.get_attribute('aria-describedby')}")
        cycle = {"Pending": "Done", "Done": "Skipped", "Skipped": "Pending"}
        expected = cycle[state.inner_text()]

        with page.expect_response(lambda r: r.url.endswith("/daily/save")) as saved:
            toggle.click()
        assert saved.value.ok
        page.reload()
        assert state.inner_text() == expected, "the change did not survive a reload"

        assert problems == []
        page.route("**/daily/save", lambda route: route.abort())
        toggle.click()
        error = page.locator("#feedback-error")
        error.get_by_text("Network error. Your changes were not confirmed.").wait_for()
        page.wait_for_timeout(4500)  # Why: past the success toast's 4 s
        assert error.locator(".feedback-message").count() == 1, "an error must wait for the user"
        error.locator("[data-feedback-dismiss]").click()
        assert error.locator(".feedback-message").count() == 0
        # Why: the browser and htmx each log the aborted request, and nothing else should log.
        assert {p.split(" ")[0] for p in problems} <= {"Failed", "htmx:sendError", "htmx:afterRequest"}, problems
    finally:
        context.close()


def test_a_lost_note_survives_a_reload_and_a_server_error_is_named(site):
    """A failed save keeps what was typed for this tab, and a 500 is not reported as a lost connection."""
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/daily")
        notes = page.locator("#daily-form textarea[name=notes]")
        page.locator("#daily-form .card", has=page.locator("textarea[name=notes]")).get_by_role(
            "button", name="Edit"
        ).click()
        error = page.locator("#feedback-error")

        page.route("**/daily/save", lambda route: route.fulfill(status=500, body="boom"))
        notes.fill("Server error probe")
        notes.blur()
        error.get_by_text("Server error. Your changes were not confirmed.").wait_for()
        page.unroute("**/daily/save")

        page.route("**/daily/save", lambda route: route.abort())
        notes.fill("Smoke test draft note")
        notes.blur()
        error.get_by_text("Network error. Your changes were not confirmed.").wait_for()
        page.unroute("**/daily/save")

        page.reload()
        error.get_by_text("A draft from a failed network request was restored.").wait_for()
        assert notes.input_value() == "Smoke test draft note"
    finally:
        context.close()


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_the_tray_stays_clear_of_the_page_and_success_clears_itself(site, width):
    context, page, problems, base = _signed_in(site, width)
    try:
        # Why: the toast's 4 s run from DOMContentLoaded, and a slow stylesheet or script can outlast the load event.
        page.goto(f"{base}/settings?tab=data&msg=Saved+by+the+smoke+test", wait_until="domcontentloaded")
        tray = page.locator("#notification-tray")
        toast = tray.locator(".feedback-message", has_text="Saved by the smoke test")
        toast.wait_for()
        assert tray.evaluate("el => getComputedStyle(el).position") == "fixed"

        # Why: measured after the slide-in, which moves it by a few pixels.
        toast.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        box = toast.bounding_box()
        viewport = page.viewport_size
        assert box["y"] > viewport["height"] / 2, "it sits low, away from the heading and the tabs"
        assert box["height"] <= 64, "one line, not a banner"
        tabs = page.locator("main .tabs").first.bounding_box()
        assert box["y"] > tabs["y"] + tabs["height"], "the heading and tabs stay readable"
        bar = page.locator(".bottom-bar")
        if bar.is_visible():
            assert box["y"] + box["height"] <= bar.bounding_box()["y"], "and the bottom bar stays tappable"

        page.mouse.wheel(0, 600)
        assert abs(toast.bounding_box()["y"] - box["y"]) < 2
        toast.wait_for(state="detached", timeout=8000)
        assert tray.evaluate("el => getComputedStyle(el).pointerEvents") == "none", "the gaps must not swallow clicks"
        assert problems == []
    finally:
        context.close()


def test_controls_answer_on_press_and_a_confirmation_never_takes_a_click(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/settings?tab=general&msg=Saved", wait_until="domcontentloaded")
        toast = page.locator(".feedback-success")
        toast.wait_for()
        assert toast.evaluate("el => getComputedStyle(el).pointerEvents") == "none"

        # Why: releasing the press over the first button, a submit, would post the form and navigate away mid-test.
        page.evaluate("window.submitted = 0; document.addEventListener('submit', () => window.submitted++, true)")
        button = page.locator("main .btn").first
        button.hover()
        page.mouse.down()
        try:
            # Why: poll for the end of the 120 ms transition instead of sleeping a fixed time.
            page.wait_for_function(
                "el => getComputedStyle(el).transform.startsWith('matrix(0.97')",
                arg=button.element_handle(),
                timeout=2000,
            )
        finally:
            page.mouse.move(0, 0)
            page.mouse.up()
        assert page.evaluate("window.submitted") == 0, "the press must not submit the form"

        color = "document.querySelector('meta[name=theme-color]').content"
        assert page.evaluate(color) == "#06080d"
        page.click("#theme-toggle")
        assert page.evaluate(color) == "#ffffff", "the status bar follows the chosen theme"
        page.click("#theme-toggle")
    finally:
        context.close()


def test_a_date_picker_offers_no_day_past_the_inputs_max(site):
    """The picker replaces the native input, so it must carry max over itself (#252)."""
    context, page, problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/bloodwork/all?marker=1")
        picker = page.locator('input.flatpickr-input[name="date"]').first
        picker.wait_for(state="attached")
        today = page.evaluate("new Date().toLocaleDateString('sv')")
        offered = picker.evaluate(
            "(el, day) => { const next = new Date(day + 'T00:00'); next.setDate(next.getDate() + 1);"
            " return [el.max, el._flatpickr.isEnabled(day), el._flatpickr.isEnabled(next)]; }",
            today,
        )
        assert offered == [today, True, False]
        assert not problems, problems
    finally:
        context.close()


def test_the_daily_count_follows_only_the_routines_it_lists(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/daily")
        counter = page.locator("#done-count")
        assert counter.inner_text().endswith("/3")
        routine = page.locator("[data-routines] .toggle-group").first
        state = routine.locator(".toggle-state")
        # Why: whatever a run left behind, bring it to Pending so the next tap is Done.
        for _ in range(2):
            if state.inner_text() != "Pending":
                with page.expect_response(lambda r: r.url.endswith("/daily/save")):
                    routine.locator(".toggle-btn").click()
        before = int(counter.inner_text().split("/")[0])
        with page.expect_response(lambda r: r.url.endswith("/daily/save")):
            routine.locator(".toggle-btn").click()
        after = int(counter.inner_text().split("/")[0])
        assert after == before + 1
        with page.expect_response(lambda r: r.url.endswith("/daily/save")):
            page.locator(".andy-item--task .toggle-btn").first.click()
        assert int(counter.inner_text().split("/")[0]) == after, "an A.N.D.Y. task is not a routine"
    finally:
        context.close()


def test_a_narrow_phone_keeps_names_and_labels_whole(site):
    context, page, _problems, base = _signed_in(site, 320)
    try:
        page.goto(f"{base}/training")
        names = page.locator(".pb-movement-head h4")
        assert names.count() > 0
        for index in range(min(names.count(), 3)):
            box = names.nth(index).bounding_box()
            assert box["width"] > 60, "a name squeezed beside its load stacks letter by letter"
        page.goto(f"{base}/settings?tab=general")
        split = page.evaluate(
            """() => [...document.querySelectorAll('.settings-tabs a')]
                .filter(a => a.scrollWidth > a.clientWidth || getComputedStyle(a).overflowWrap !== 'normal')
                .map(a => a.textContent.trim())"""
        )
        assert split == [], "a tab label must fit whole, not break mid-word"
    finally:
        context.close()


def test_a_phone_gets_native_touch_behaviour(site):
    browser, base, session, _log = site
    context = _new_context(
        browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, storage_state=session
    )
    page = context.new_page()
    try:
        page.goto(f"{base}/goals")
        highlight = page.evaluate("getComputedStyle(document.documentElement).webkitTapHighlightColor")
        assert highlight in ("rgba(0, 0, 0, 0)", "transparent")
        button = page.locator(".bottom-bar .tab-item").first
        assert button.evaluate("el => getComputedStyle(el).touchAction") == "manipulation"
        assert button.evaluate("el => getComputedStyle(el).userSelect") == "none"
        # Why: iOS zooms the page into any field under 16px and does not zoom back out.
        small = """() => [...document.querySelectorAll('input:not([type=hidden]), select, textarea')]
            .filter(el => parseFloat(getComputedStyle(el).fontSize) < 16)
            .map(el => el.name || el.className)"""
        assert page.evaluate(small) == []
        # Why: past the phone breakpoint on touch, as on a tablet or a phone held sideways.
        page.set_viewport_size({"width": 820, "height": 600})
        page.goto(f"{base}/daily")
        assert page.evaluate(small) == []
    finally:
        context.close()


HOVER_GATE = "(hover: hover) and (pointer: fine)"
_BACKGROUND = "el => getComputedStyle(el).backgroundColor"


def test_a_tap_keeps_no_hover_style_and_a_mouse_still_gets_one(site):
    """A touch browser applies :hover on tap and keeps it, so hover styles wait
    for a hovering pointer (#201). The goal delete button, which only hover
    reveals, stays shown on a touch screen wide enough to have it."""
    browser, base, session, _log = site
    mouse = _new_context(browser, viewport={"width": 1280, "height": 900}, storage_state=session)
    touch = _new_context(
        browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, storage_state=session
    )
    try:
        page = mouse.new_page()
        page.goto(f"{base}/goals")
        assert page.evaluate(f"matchMedia('{HOVER_GATE}').matches")
        link = page.locator(".nav-links a:not(.active)").first
        page.mouse.move(0, page.viewport_size["height"] - 1)
        resting = link.evaluate(_BACKGROUND)
        link.hover()
        link.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        assert link.evaluate(_BACKGROUND) != resting, "a mouse no longer gets the hover style"
        delete = page.locator(".goal-item .goal-delete-btn").first
        assert delete.evaluate("el => getComputedStyle(el).opacity") == "0"
        delete.locator("xpath=ancestor::article[contains(@class, 'goal-item')]").hover()
        delete.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        assert delete.evaluate("el => getComputedStyle(el).opacity") == "1"

        page = touch.new_page()
        page.goto(f"{base}/goals")
        assert not page.evaluate(f"matchMedia('{HOVER_GATE}').matches")
        summary = page.locator("details summary").first
        resting = summary.evaluate(_BACKGROUND)
        summary.tap()
        summary.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        assert summary.evaluate(_BACKGROUND) == resting, "the tapped control kept its hover style"
        # Why: past the phone breakpoint on touch, as on a tablet, nothing can hover the row.
        page.set_viewport_size({"width": 820, "height": 600})
        delete = page.locator(".goal-item .goal-delete-btn").first
        assert delete.is_visible()
        assert delete.evaluate("el => getComputedStyle(el).opacity") == "1"
    finally:
        mouse.close()
        touch.close()


def test_a_job_card_does_not_replay_its_entrance_on_every_poll(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    card = (
        '<article id="job-status-9"><div id="job-status-body-9" class="job-status-card job-status-queued"></div>'
        "</article>"
        '<div class="tray-poller" hx-get="/api/jobs/active" hx-trigger="every 500ms" '
        'hx-target="#job-notifications" hx-swap="innerHTML" hx-sync="#job-notifications:replace"></div>'
    )
    try:
        page.route("**/api/jobs/active*", lambda route: route.fulfill(content_type="text/html", body=card))
        page.add_init_script(
            """window.__entrances = 0;
            document.addEventListener('animationstart', event => {
                if (event.animationName === 'notification-enter') window.__entrances += 1;
            }, true);"""
        )
        page.goto(f"{base}/settings?tab=general")
        page.locator("#job-status-9").wait_for()
        page.wait_for_timeout(2500)
        assert page.evaluate("window.__entrances") == 1, "one card, one entrance, however many polls"
    finally:
        context.close()


def test_a_finished_job_clears_itself_unless_held_and_a_failed_one_stays(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["desktop"])
    cards = "".join(
        f'<article id="job-status-{job_id}"><div id="job-status-body-{job_id}" class="job-status-card" '
        f'data-job-id="{job_id}" data-job-kind="oura_sync" data-job-status="{status}">{status}'
        '<button type="button" data-job-dismiss>x</button></div></article>'
        for job_id, status in ((9, "succeeded"), (10, "failed"))
    )
    try:
        page.route("**/api/jobs/active*", lambda route: route.fulfill(content_type="text/html", body=cards))
        page.goto(f"{base}/settings?tab=general&job_id=9")
        succeeded, failed = page.locator("#job-status-9"), page.locator("#job-status-10")
        succeeded.wait_for()
        # Why: well inside the card's 6 s, so its own dismissal cannot be what clears the URL.
        page.wait_for_url(lambda url: "job_id" not in url, timeout=2000)

        succeeded.hover()
        page.wait_for_timeout(7000)  # Why: past the 6 s a finished job is shown for.
        assert succeeded.count() == 1, "a card under the pointer must not vanish"
        page.mouse.move(0, 0)
        succeeded.wait_for(state="detached", timeout=8000)
        assert failed.count() == 1, "a failure stays until it is read"
    finally:
        context.close()


def test_a_finished_job_with_a_notice_shows_it_and_stays_until_dismissed(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["phone"])
    card = (
        '<article id="job-status-9"><div id="job-status-body-9" class="job-status-card job-status-succeeded '
        'job-status-notice" data-job-id="9" data-job-kind="medical_import" data-job-status="succeeded" '
        'data-job-notice><div class="job-status-heading"><div><h4>Import</h4><p>Skipped 1 result.</p></div>'
        '<button type="button" data-job-dismiss>x</button></div></div></article>'
    )
    try:
        page.route("**/api/jobs/active*", lambda route: route.fulfill(content_type="text/html", body=card))
        page.goto(f"{base}/settings?tab=general&job_id=9")
        notice = page.locator("#job-status-9 p")
        notice.wait_for()
        page.wait_for_timeout(7000)  # Why: past the 6 s a plain success is shown for.
        assert notice.is_visible(), "a skip notice must stay until it is read"
        assert "job_id=9" in page.url, "a refresh has to bring the unread notice back"
        page.locator("#job-status-9 [data-job-dismiss]").click()
        page.wait_for_url(lambda url: "job_id" not in url, timeout=2000)
    finally:
        context.close()


def test_the_phone_menu_opens_over_a_waiting_notification(site):
    context, page, _problems, base = _signed_in(site, WIDTHS["phone"])
    try:
        page.goto(f"{base}/settings?tab=data&err=Stays+until+dismissed")
        page.locator(".feedback-error").wait_for()
        page.locator(".tab-item-wrap > button").first.click()
        menu = page.locator(".tab-dropdown.show")
        menu.wait_for()
        last = menu.locator("a, button").last
        last.evaluate("el => Promise.all(document.getAnimations().map(a => a.finished))")
        box = last.bounding_box()
        assert page.evaluate(
            "([x, y]) => document.elementFromPoint(x, y).closest('.tab-dropdown') !== null",
            [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
        ), "the tray sits over the menu"
    finally:
        context.close()


def test_scripted_pages_run_under_the_content_security_policy(site):
    context, page, problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        for name, path in CSP_PAGES.items():
            problems.clear()
            page.goto(base + path)
            page.wait_for_load_state("networkidle")
            assert problems == [], f"{name}: console errors {problems}"

        # Why: the CSP build refuses what the standard build allowed, such as x-model on a loop item's field.
        page.goto(f"{base}/experiments/new")
        source = page.locator("input[name=source_matches]")
        assert source.is_visible(), "a minutes metric offers the Oura source field"
        page.select_option("select[name=metric_kinds]", "count")
        source.wait_for(state="hidden")
        page.locator("input[name=metric_targets]").wait_for(state="visible")
        assert problems == []
    finally:
        context.close()


def test_phone_tables_fit_and_the_header_keeps_log_out_away_from_settings(site):
    """From the design review: on a phone the exercise library and Oura history
    hid most of their columns, and Log out sat one icon from Settings."""
    context, page, problems, base = _signed_in(site, WIDTHS["phone"])
    try:
        for path in ("/settings?tab=configuration", "/wearables"):
            page.goto(base + path)
            page.wait_for_load_state("networkidle")
            sideways = page.evaluate(
                """() => {
                    document.querySelectorAll('details').forEach(d => { d.open = true; });
                    document.querySelectorAll('[data-view-for]').forEach(v => { v.hidden = false; });
                    return [...document.querySelectorAll('.overflow-x')]
                        .filter(box => box.querySelector('table') && box.scrollWidth > box.clientWidth + 1)
                        .map(box => box.querySelector('table').className || 'table');
                }"""
            )
            assert sideways == [], f"{path}: tables still scroll sideways on a phone: {sideways}"

        header = page.locator("nav.top-nav")
        assert header.get_by_role("link", name="Settings").is_hidden()
        assert header.get_by_role("button", name="Log out").is_hidden()
        page.locator("button[aria-controls=tab-more-menu]").click()
        page.locator("#tab-more-menu").get_by_role("button", name="Log out").wait_for(state="visible")
        assert problems == []
    finally:
        context.close()


def test_a_json_export_restores_through_the_check_page(site, tmp_path):
    """#48: the upload is multipart, the confirm asks first, and the report fits a phone."""
    context, page, problems, base = _signed_in(site, WIDTHS["phone"])
    try:
        page.goto(f"{base}/settings?tab=data")
        with page.expect_download() as download:
            page.get_by_role("link", name="Download JSON").click()
        export = tmp_path / "export.json"
        download.value.save_as(export)

        page.set_input_files("input[name=file]", str(export))
        page.get_by_role("button", name="Check file").click()
        page.wait_for_url("**/settings/import/*")
        assert page.get_by_role("cell", name="Daily logs").count() == 1
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, f"the check page is {overflow}px wider than a phone"

        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="Replace my data").click()
        page.wait_for_url("**/settings?tab=data*")
        assert "Data restored" in page.content()
        assert problems == []
    finally:
        context.close()


def _painted_share(page, canvas_id):
    return page.evaluate(
        """(id) => {
            const canvas = document.getElementById(id);
            const chart = Chart.getChart(canvas);
            chart.stop();
            chart.update('none');
            const { data } = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height);
            let count = 0;
            for (let i = 3; i < data.length; i += 4) if (data[i] > 40) count += 1;
            return count / (canvas.width * canvas.height);
        }""",
        canvas_id,
    )


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_the_wearables_page_filters_by_device_and_draws_garmin_body_battery(site, width):
    """The seeded account wears both devices: each gets its own series, and Garmin's own chart draws."""
    context, page, problems, base = _signed_in(site, width)
    try:
        page.goto(f"{base}/oura/readiness")
        page.wait_for_load_state("networkidle")
        assert page.url == f"{base}/wearables/readiness"
        monthly = page.evaluate(
            "() => Chart.getChart(document.getElementById('monthlyChart')).data.datasets.map(d => d.label)"
        )
        assert monthly == ["Oura - Readiness", "Garmin - Readiness"]
        assert _painted_share(page, "bodyBatteryChart") > 0.005
        for canvas in ("dailyTrendChart-oura", "dailyTrendChart-garmin", "bodyBatteryChart", "monthlyChart"):
            assert page.locator(f"#{canvas}").bounding_box()["width"] > 200, f"{canvas} has no width at {width}px"

        page.locator("nav.source-filter").get_by_role("link", name="Oura").click()
        page.wait_for_load_state("networkidle")
        assert page.url == f"{base}/wearables/readiness?source=oura"
        assert page.locator("nav.source-filter a[aria-current]").inner_text() == "Oura"
        assert page.locator("#bodyBatteryChart").count() == 0
        monthly = page.evaluate("() => Chart.getChart(document.getElementById('monthlyChart')).data.datasets.length")
        assert monthly == 1
        assert problems == []
    finally:
        context.close()


def test_g_then_w_opens_the_wearables_page(site):
    context, page, problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/daily")
        page.wait_for_load_state("networkidle")
        page.keyboard.press("g")
        page.keyboard.press("w")
        page.wait_for_url(f"{base}/wearables")
        assert problems == []
    finally:
        context.close()


def test_the_shortcut_overlay_shows_translations_as_text(site):
    """A translation is data: markup in one must not become elements."""
    context, page, problems, base = _signed_in(site, WIDTHS["desktop"])
    try:
        page.goto(f"{base}/daily")
        page.evaluate("""() => { i18nCatalog = {Dashboard: '<b id="injected">x</b>'}; }""")
        page.keyboard.press("?")
        overlay = page.locator(".shortcut-overlay")
        overlay.wait_for()
        assert '<b id="injected">x</b>' in overlay.inner_text()
        assert page.locator("#injected").count() == 0
        assert overlay.locator("kbd").count() >= 20 and "←" in overlay.inner_text()
        assert problems == []
    finally:
        context.close()


def _swipe(page, from_x, to_x):
    page.evaluate(
        """([fromX, toX]) => {
            const target = document.querySelector('#daily-form');
            const at = (x) => [new Touch({identifier: 1, target, clientX: x, clientY: 200})];
            target.dispatchEvent(new TouchEvent('touchstart', {bubbles: true, touches: at(fromX), changedTouches: at(fromX)}));
            target.dispatchEvent(new TouchEvent('touchend', {bubbles: true, touches: [], changedTouches: at(toX)}));
        }""",
        [from_x, to_x],
    )


def test_a_swipe_on_daily_follows_the_pages_own_day_links(site):
    browser, base, session, _log = site
    context = _new_context(browser, viewport={"width": 390, "height": 844}, has_touch=True, storage_state=session)
    try:
        page = context.new_page()
        page.goto(f"{base}/daily/2026-01-10")
        with page.expect_navigation():
            _swipe(page, 300, 100)
        assert page.url.endswith("/daily/2026-01-11")
        with page.expect_navigation():
            _swipe(page, 100, 300)
        assert page.url.endswith("/daily/2026-01-10")
    finally:
        context.close()


@pytest.mark.parametrize("width", WIDTHS.values(), ids=WIDTHS.keys())
def test_the_landing_page_renders_and_opens_the_request_panel(site, width):
    """A signed-out visitor at / sees the landing page (#168): no console errors,
    nothing wider than the screen, and Request access opens its panel."""
    browser, base, _session, _log = site
    phone = width < 600
    context = _new_context(browser, viewport={"width": width, "height": 844 if phone else 900}, is_mobile=phone)
    page = context.new_page()
    problems: list[str] = []
    page.on("console", lambda message: message.type == "error" and problems.append(message.text))
    page.on("pageerror", lambda error: problems.append(str(error)))
    try:
        page.goto(base + "/")
        page.wait_for_load_state("networkidle")
        assert page.url == base + "/"
        assert page.locator(".lp-hero h1").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
        page.locator(".lp-hero .lp-request > summary").click()
        panel = page.locator(".lp-hero .lp-request-panel")
        assert panel.is_visible() and "contact@example.com" in panel.inner_text()
        # Why: images above the fold are drawn; the lazy ones below must at least be served.
        assert page.evaluate(
            "[...document.querySelectorAll('img:not([loading=lazy])')].every(img => img.complete && img.naturalWidth > 0)"
        )
        for src in page.evaluate("[...document.querySelectorAll('img[loading=lazy]')].map(img => img.src)"):
            assert page.request.get(src).ok, src
        assert problems == []
    finally:
        context.close()


def test_a_sign_in_link_opened_in_the_same_browser_signs_in_without_a_click(site):
    """Asked for here, the emailed link signs in by itself (#168): the confirm
    page sends its own form, and the browser lands past /login."""
    browser, base, _session, log_path = site
    context = _new_context(browser)
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    try:
        page.goto(f"{base}/login")
        page.fill("input[name=username]", DEMO_EMAIL)
        page.click("button[type=submit]")
        page.click("form[action='/login/link'] button[type=submit]")
        page.wait_for_selector(".auth-info")
        link = None
        for _ in range(50):
            found = re.findall(r"https?://\S+/login/link\?token=[\w-]+", log_path.read_text(errors="replace"))
            if found:
                link = found[-1]
                break
            time.sleep(0.1)
        assert link, "the sign-in link was logged"
        page.goto(link.replace(link.split("/login/")[0], base))
        page.wait_for_url(lambda url: "/login" not in url)
        assert problems == []
    finally:
        context.close()


@pytest.mark.parametrize("path", ["/login", "/signup"])
def test_signed_out_pages_run_their_scripts(site, path):
    """These pages stand alone, outside base.html: app.js there once stopped at
    its first translated string, so nothing after it ran."""
    browser, base, _session, _log = site
    context = _new_context(browser)
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    try:
        page.goto(base + path)
        page.wait_for_load_state("networkidle")
        assert problems == []
    finally:
        context.close()


_INSETS = """insets => Object.entries(insets).forEach(
    ([edge, px]) => document.documentElement.style.setProperty(`--safe-${edge}`, `${px}px`))"""
_BOX = "el => { const r = el.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height}; }"


def test_fixed_bars_clear_the_notch_and_the_home_indicator(site):
    """With viewport-fit=cover an iPhone reports its unsafe edges (#201). Chromium
    reports none, so the test sets the inset properties the stylesheet reads:
    this proves the layout arithmetic, not that a device reports the insets."""
    browser, base, session, _log = site
    context = _new_context(
        browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, storage_state=session
    )
    try:
        page = context.new_page()
        page.goto(f"{base}/settings?tab=data&err=Stays+until+dismissed")
        page.locator(".feedback-error").wait_for()
        assert "viewport-fit=cover" in page.get_attribute("meta[name=viewport]", "content")
        nav, bar, tab = (
            page.locator(".top-nav"),
            page.locator(".bottom-bar"),
            page.locator(".bottom-bar .tab-item").first,
        )
        assert nav.evaluate(_BOX)["height"] == 70
        assert bar.evaluate(_BOX)["height"] == 64
        tab_height = tab.evaluate(_BOX)["height"]

        page.evaluate(_INSETS, {"top": 47, "bottom": 34})
        nav_box = nav.evaluate(_BOX)
        assert nav_box["height"] == 70 + 47
        assert page.locator(".nav-logo").evaluate(_BOX)["top"] >= 47, "the logo sits under the status bar"
        assert page.locator(".skip-link").evaluate(_BOX)["bottom"] <= 0, "the skip link shows unfocused"
        first = page.locator("main.container > *:not(script)").first
        assert first.evaluate(_BOX)["top"] >= nav_box["bottom"], "the page starts under the nav"
        bar_box, tab_box = bar.evaluate(_BOX), tab.evaluate(_BOX)
        assert bar_box["height"] == 64 + 34
        assert tab_box["height"] == tab_height, "the inset squeezed the tab row"
        assert tab_box["bottom"] <= 844 - 34, "a tab sits on the home indicator"
        tray = page.locator(".feedback-error").evaluate(_BOX)
        assert tray["bottom"] <= bar_box["top"], "the notification sits on the bottom bar"

        # Why: sideways, the notch and the rounded corners are at the left and right.
        page.set_viewport_size({"width": 844, "height": 390})
        page.evaluate(_INSETS, {"top": 0, "bottom": 21, "left": 47, "right": 47})
        assert page.locator(".nav-logo").evaluate(_BOX)["left"] >= 47
        assert page.locator(".nav-end").evaluate(_BOX)["right"] <= 844 - 47
        assert first.evaluate(_BOX)["left"] >= 47
        tray = page.locator(".feedback-error").evaluate(_BOX)
        assert tray["right"] <= 844 - 47
        assert tray["bottom"] <= 390 - 21

        # Why: the sign-in card fills a phone's width, so the wrapper's padding is what keeps it clear.
        signed_out = _new_context(browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        try:
            page = signed_out.new_page()
            page.goto(f"{base}/login")
            assert "viewport-fit=cover" in page.get_attribute("meta[name=viewport]", "content")
            page.evaluate(_INSETS, {"left": 30, "right": 30})
            card = page.locator(".auth-card").evaluate(_BOX)
            assert card["left"] >= 30 and card["right"] <= 390 - 30
        finally:
            signed_out.close()
    finally:
        context.close()


def test_the_training_dialog_stays_inside_the_safe_area(site):
    """viewport-fit=cover lets the top layer reach under the notch and the home
    indicator, so the modal day dialog must size and centre itself from the insets."""
    browser, base, session, _log = site
    context = _new_context(
        browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, storage_state=session
    )
    try:
        page = context.new_page()
        page.goto(f"{base}/training")
        page.goto(base + page.locator("a[data-calendar-dialog]").first.get_attribute("href"))
        dialog = page.locator("dialog.training-dialog")
        assert dialog.evaluate("d => d.matches(':modal')")
        close = page.locator(".training-dialog-close")

        page.evaluate(_INSETS, {"top": 47, "bottom": 34})
        box, button = dialog.evaluate(_BOX), close.evaluate(_BOX)
        assert box["top"] >= 47 and button["top"] >= 47, "the dialog sits under the status bar"
        assert box["bottom"] <= 844 - 34, "the dialog runs onto the home indicator"
        assert box["left"] >= 0 and box["right"] <= 390

        page.set_viewport_size({"width": 844, "height": 390})
        page.evaluate(_INSETS, {"top": 0, "bottom": 21, "left": 47, "right": 47})
        box, button = dialog.evaluate(_BOX), close.evaluate(_BOX)
        assert box["left"] >= 47 and box["right"] <= 844 - 47, "the dialog sits under the side notch"
        assert button["right"] <= 844 - 47
        assert box["top"] >= 0 and box["bottom"] <= 390 - 21
        assert abs((box["left"] - 47) - (844 - 47 - box["right"])) <= 1, "the dialog is off centre in the safe area"

        # Why: the offline banner spans the screen, so its text must keep clear of the side insets.
        padding = page.locator("#offline-banner").evaluate(
            "el => { const s = getComputedStyle(el); return [parseFloat(s.paddingLeft), parseFloat(s.paddingRight)]; }"
        )
        assert padding == [47, 47]
    finally:
        context.close()


def test_the_day_jump_navigates_without_a_token_and_its_select_follows_the_theme(site):
    """A GET form must not carry the CSRF token into the URL, history and logs.

    The day jump shows only on a phone, where the calendar is too small to tap."""
    context, page, _problems, base = _signed_in(site, WIDTHS["phone"])
    popup = """() => {
        const select = document.querySelector('.training-date-jump select');
        return [getComputedStyle(select).colorScheme, getComputedStyle(select.options[0]).backgroundColor];
    }"""
    try:
        page.goto(f"{base}/training")
        assert page.evaluate(popup) == ["dark", "rgb(21, 26, 40)"], "the dark theme opens a dark popup"
        page.click("#theme-toggle")
        assert page.evaluate(popup) == ["light", "rgb(255, 255, 255)"], "the light theme opens a light popup"

        jump = page.locator(".training-date-jump")
        day = jump.locator("option").first.get_attribute("value")
        jump.locator("select").select_option(day)
        jump.locator("button[type=submit]").click()
        page.wait_for_url(lambda url: f"day={day}" in url)
        assert "_csrf_token" not in page.url
    finally:
        context.close()


_TEXT_CONTRAST = """el => {
    const channels = color => color.match(/[0-9.]+/g).map(Number);
    const over = (under, [r, g, b, a = 1]) => [r, g, b].map((c, i) => c * a + under[i] * (1 - a));
    const luminance = rgb => rgb
        .map(c => c / 255)
        .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
        .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    const layers = [];
    for (let node = el; node; node = node.parentElement) {
        layers.unshift(channels(getComputedStyle(node).backgroundColor));
    }
    const background = layers.reduce(over, [255, 255, 255]);
    const text = over(background, channels(getComputedStyle(el).color));
    const [darker, lighter] = [luminance(text), luminance(background)].sort((a, b) => a - b);
    return (lighter + 0.05) / (darker + 0.05);
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_beta_badge_is_readable_in_both_themes(site, theme):
    context, page, _problems, base = _signed_in(site, WIDTHS["phone"])
    try:
        context.add_init_script(f"localStorage.setItem('virgil-theme', '{theme}')")
        page.goto(f"{base}/settings?tab=integrations")
        assert page.locator("html").get_attribute("data-theme") == theme
        ratio = page.locator("#garmin .beta-badge").evaluate(_TEXT_CONTRAST)
        assert ratio >= 4.5, f"the Beta badge text is {ratio:.2f}:1 on its card"
    finally:
        context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_legal_pages_space_their_paragraphs_and_keep_links_readable(site, theme, path):
    browser, base, _session, _log = site
    context = _new_context(browser, viewport={"width": WIDTHS["phone"], "height": 844}, is_mobile=True)
    try:
        context.add_init_script(f"localStorage.setItem('virgil-theme', '{theme}')")
        page = context.new_page()
        page.goto(base + path)
        assert page.locator("html").get_attribute("data-theme") == theme
        gaps = page.evaluate(
            """() => [...document.querySelectorAll('.legal-body p + p')].map(p =>
                p.getBoundingClientRect().top - p.previousElementSibling.getBoundingClientRect().bottom)"""
        )
        assert gaps and min(gaps) >= 8, f"consecutive paragraphs are {min(gaps or [0]):.1f}px apart"
        ratio = page.locator(".legal-body a").first.evaluate(_TEXT_CONTRAST)
        assert ratio >= 4.5, f"a link is {ratio:.2f}:1 on its card"
    finally:
        context.close()


def _choose_language(page, base, language):
    page.goto(f"{base}/settings?tab=general")
    page.locator(f"form[action='/language'] button[value={language}]").first.click()
    page.wait_for_load_state("networkidle")


def test_polish_history_labels_fit_their_cells_on_a_phone(site):
    """From the review of #350: at 390 px in Polish, Gotowość and Aktywność ran into each other."""
    context, page, problems, base = _signed_in(site, WIDTHS["phone"])
    try:
        _choose_language(page, base, "pl")
        page.goto(f"{base}/wearables")
        page.wait_for_load_state("networkidle")
        crowded = page.evaluate(
            """() => {
                document.querySelectorAll('details').forEach(d => { d.open = true; });
                const rows = ['hist-daily', 'hist-monthly'].map(id => document.getElementById(id));
                rows.forEach(box => { box.hidden = false; });
                return rows.flatMap(box => [...box.querySelectorAll('tbody tr:first-child td[data-label]')])
                    .filter(cell => cell.scrollWidth > cell.clientWidth)
                    .map(cell => `${cell.closest('[id]').id}: ${cell.dataset.label}`);
            }"""
        )
        assert crowded == [], f"labels wider than their cell: {crowded}"
        assert problems == []
    finally:
        _choose_language(page, base, "en")
        context.close()
