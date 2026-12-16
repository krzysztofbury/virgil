"""The wearables page (#334): both devices charted apart, a device filter, Garmin's own readings, and /oura moved.

An account here holds synthetic Oura and Garmin rows on the same dates with
values far apart (Oura in the 70s and 80s, Garmin in the 10s and 20s), so a
series or a card that mixed the two devices shows up as a value from the wrong
range.
"""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from app.routers.wearables import METRICS
from tests.helpers import csrf_token, user_db_path

TODAY = date.today()


def _day(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _month(months_ago: int) -> str:
    first = TODAY.replace(day=1)
    for _ in range(months_ago):
        first = (first - timedelta(days=1)).replace(day=1)
    return first.isoformat()[:7]


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _execute(*statements: tuple[str, tuple | list]) -> None:
    with closing(sqlite3.connect(user_db_path())) as conn:
        for sql, args in statements:
            if isinstance(args, list):
                conn.executemany(sql, args)
            else:
                conn.execute(sql, args)
        conn.commit()


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    with closing(sqlite3.connect(user_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, args)]


@pytest.fixture
def two_devices(auth_client):
    """Oura months 2 and 1 ago, Garmin months 1 and 0 ago; both devices on the last 8 days; Garmin-only readings."""
    _execute(
        (
            "INSERT INTO wearable_monthly (month, source, sleep_score) VALUES (?, ?, ?)",
            [
                (_month(2), "oura", 80.0),
                (_month(1), "oura", 82.0),
                (_month(1), "garmin", 21.0),
                (_month(0), "garmin", 23.0),
            ],
        ),
        (
            "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, hrv_avg, resting_hr, steps) "
            "VALUES (?, 'oura', ?, ?, 50, 55, 8000)",
            [(_day(i), 80 + i, 70 + i) for i in range(8)],
        ),
        (
            "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, hrv_avg, resting_hr, steps, "
            "body_battery_morning, body_battery_high, body_battery_low) VALUES (?, 'garmin', ?, ?, 9, 99, 14, ?, ?, ?)",
            [(_day(i), 10 + i, 20 + i, 60 + i, 90 + i, 5 + i) for i in range(8)],
        ),
        (
            "INSERT INTO wearable_fitness (date, source, metric, value, label) VALUES (?, 'garmin', ?, ?, ?)",
            [
                (_day(30), "vo2max", 47.0, None),
                (_day(2), "vo2max", 51.5, None),
                (_day(1), "training_status", None, "Productive"),
            ],
        ),
        (
            "INSERT INTO wearable_workouts (source, source_id, date, activity, duration_minutes, distance_meters) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [("garmin", "g-1", _day(1), "trail run", 61, 10500.0), ("oura", "o-1", _day(2), "yoga", 33, None)],
        ),
    )
    return auth_client


def _monthly_series(html: str) -> list[dict]:
    return json.loads(re.search(r"var series = (\[.*?\]);", html).group(1))


def test_oura_and_its_metric_pages_redirect_to_the_wearables_page(auth_client):
    page = auth_client.get("/oura", follow_redirects=False)
    metric = auth_client.get("/oura/readiness?weeks=4&source=garmin", follow_redirects=False)

    assert (page.status_code, page.headers["location"]) == (301, "/wearables")
    assert (metric.status_code, metric.headers["location"]) == (301, "/wearables/readiness?weeks=4&source=garmin")
    assert auth_client.get("/oura").url.path == "/wearables"


@pytest.mark.parametrize("metric", [m[0] for m in METRICS])
def test_an_old_oura_link_to_each_metric_lands_on_that_metrics_wearables_page(auth_client, metric):
    response = auth_client.get(f"/oura/{metric}", follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (301, f"/wearables/{metric}")


@pytest.mark.parametrize("metric", ["unknown", "readiness%20", "READINESS", "sleep_score.."])
def test_an_old_oura_link_to_an_unknown_metric_lands_on_the_wearables_page(auth_client, metric):
    """The wearables page shows its first metric for a name it does not know, so the
    redirect goes there without carrying the name over (code scanning alert 28)."""
    response = auth_client.get(f"/oura/{metric}?weeks=4", follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (301, "/wearables?weeks=4")


def test_each_device_gets_its_own_monthly_series_over_the_shared_months(two_devices):
    series = _monthly_series(two_devices.get("/wearables").text)

    assert series == [
        {"label": "Oura", "color": "168, 85, 247", "values": [80.0, 82.0, None]},
        {"label": "Garmin", "color": "14, 165, 233", "values": [None, 21.0, 23.0]},
    ]


def test_the_device_filter_charts_and_lists_only_that_device(two_devices):
    html = two_devices.get("/wearables?source=garmin").text
    page = _text(html)

    assert _monthly_series(html) == [{"label": "Garmin", "color": "14, 165, 233", "values": [21.0, 23.0]}]
    assert "dailyTrendChart-garmin" in html
    assert "dailyTrendChart-oura" not in html
    assert f"{_day(0)} 10 20 - 9 99" in page
    assert f"{_day(0)} 80" not in page
    assert "trail run" in page
    assert "yoga" not in page


def test_the_filter_links_keep_the_metric_and_window_and_mark_the_current_device(two_devices):
    html = two_devices.get("/wearables/hrv?weeks=4&source=oura").text
    nav = html[html.index('class="tabs source-filter"') :]
    nav = nav[: nav.index("</nav>")]

    links = re.findall(r'<a href="([^"]+)"( class="active" aria-current="true")?>([^<]+)</a>', nav)
    assert [(href.replace("&amp;", "&"), bool(active), label) for href, active, label in links] == [
        ("/wearables/hrv?weeks=4", False, "All devices"),
        ("/wearables/hrv?weeks=4&source=oura", True, "Oura"),
        ("/wearables/hrv?weeks=4&source=garmin", False, "Garmin"),
    ]


def test_an_account_with_one_device_gets_no_filter(auth_client):
    _execute(("INSERT INTO wearable_daily (date, source, sleep_score) VALUES (?, 'oura', 80)", (_day(0),)))

    html = auth_client.get("/wearables").text

    assert "Today's Vitals Sleep 80 Score" in _text(html)
    assert "source-filter" not in html


def test_garmin_body_battery_and_latest_fitness_readings_show_beside_oura(two_devices):
    html = two_devices.get("/wearables").text
    page = _text(html)

    assert 'id="bodyBatteryChart"' in html
    battery = html[html.index("createLineChart('bodyBatteryChart'") :]
    assert json.dumps([67, 66, 65, 64, 63, 62, 61, 60]) in battery
    assert json.dumps([97, 96, 95, 94, 93, 92, 91, 90]) in battery
    assert json.dumps([12, 11, 10, 9, 8, 7, 6, 5]) in battery
    assert f"51.5 ml/kg/min VO2 max {_day(2)}" in page
    assert "47 ml/kg/min" not in page
    assert f"Productive Training status {_day(1)}" in page


def test_the_oura_view_hides_the_garmin_readings(two_devices):
    html = two_devices.get("/wearables?source=oura").text

    assert "dailyTrendChart-oura" in html
    assert "bodyBatteryChart" not in html
    assert "VO2 max" not in html


def test_todays_vitals_show_one_devices_whole_row_and_name_it(two_devices):
    oura_first = _text(two_devices.get("/wearables").text)
    _execute(("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')", ()))
    garmin_first = _text(two_devices.get("/wearables").text)

    assert "Today's Vitals Oura Sleep 80 Score" in oura_first
    assert "Recovery 70 Readiness 50 HRV (ms) 55 RHR (bpm)" in oura_first
    assert "Today's Vitals Garmin Sleep 10 Score" in garmin_first
    assert "Recovery 20 Readiness 9 HRV (ms) 99 RHR (bpm) 60 Body battery" in garmin_first


def test_the_readiness_baseline_compares_only_with_the_same_devices_days(two_devices):
    _execute(("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')", ()))
    page = _text(two_devices.get("/wearables").text)

    assert "Readiness 20 Garmin 7-day baseline 24 -4 versus baseline &middot; below" in page


def test_a_day_only_the_other_device_has_is_shown_and_named_as_a_fallback(two_devices):
    _execute(
        ("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'oura')", ()),
        ("DELETE FROM wearable_daily WHERE source = 'oura' AND date = ?", (_day(0),)),
    )
    page = _text(two_devices.get("/wearables").text)

    assert "Today's Vitals Garmin From Garmin: Oura has no data for this. Sleep 10 Score" in page


def test_a_device_filter_shows_that_devices_day_without_the_fallback_note(two_devices):
    _execute(
        ("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'oura')", ()),
        ("DELETE FROM wearable_daily WHERE source = 'oura' AND date = ?", (_day(0),)),
    )
    page = _text(two_devices.get("/wearables?source=garmin").text)

    assert "Today's Vitals Sleep 10 Score" in page
    assert "has no data for this" not in page


def test_missing_steps_fall_back_to_the_same_devices_yesterday_and_garmin_has_no_activity_score(two_devices):
    _execute(
        ("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')", ()),
        ("UPDATE wearable_daily SET steps = NULL WHERE source = 'garmin' AND date = ?", (_day(0),)),
        ("UPDATE wearable_daily SET steps = 4321 WHERE source = 'garmin' AND date = ?", (_day(1),)),
        ("UPDATE wearable_daily SET steps = 8765, activity_score = 77 WHERE source = 'oura' AND date = ?", (_day(1),)),
    )
    html = two_devices.get("/wearables").text
    vitals = _text(html[html.index('id="todays-vitals"') : html.index('id="metric-content"')])

    assert "Activity 4,321 Steps (yesterday)" in vitals
    assert "8,765" not in vitals


def test_the_month_form_offers_the_devices_with_the_primary_one_chosen(two_devices):
    _execute(("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')", ()))
    html = two_devices.get("/wearables").text
    select = html[html.index('<select name="source">') :]
    select = select[: select.index("</select>")]

    assert re.findall(r'<option value="(\w+)" (selected)?', select) == [("garmin", "selected"), ("oura", "")]


def _post(client, path: str, data: dict):
    return client.post(path, data={**data, "_csrf_token": csrf_token(client, "/wearables")}, follow_redirects=False)


def test_a_month_typed_in_goes_to_the_chosen_device_only(two_devices):
    response = _post(two_devices, "/wearables/save", {"month": _month(1), "source": "garmin", "sleep_score": "33"})

    assert response.status_code == 303
    assert "Garmin month saved." in response.headers["location"].replace("+", " ")
    assert _rows("SELECT source, sleep_score FROM wearable_monthly WHERE month = ? ORDER BY source", (_month(1),)) == [
        {"source": "garmin", "sleep_score": 33.0},
        {"source": "oura", "sleep_score": 82.0},
    ]


def test_a_month_without_a_device_goes_to_the_primary_one(two_devices):
    _execute(("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')", ()))
    _post(two_devices, "/wearables/save", {"month": "2024-05", "sleep_score": "44"})

    assert _rows("SELECT source FROM wearable_monthly WHERE month = '2024-05'") == [{"source": "garmin"}]


@pytest.mark.parametrize("source", ["fitbit", "Garmin", " oura x"])
def test_a_month_for_an_unknown_device_is_refused_and_nothing_is_written(two_devices, source):
    response = _post(two_devices, "/wearables/save", {"month": "2024-06", "source": source, "sleep_score": "1"})

    assert "err=" in response.headers["location"]
    assert _rows("SELECT * FROM wearable_monthly WHERE month = '2024-06'") == []


def test_deleting_a_month_removes_only_that_devices_row(two_devices):
    response = _post(two_devices, "/wearables/delete", {"month": _month(1), "source": "garmin"})

    assert "err=" not in response.headers["location"]
    assert _rows("SELECT source FROM wearable_monthly WHERE month = ?", (_month(1),)) == [{"source": "oura"}]


def test_the_workouts_history_lists_both_devices_by_name(two_devices):
    html = two_devices.get("/wearables").text
    workouts = _text(html[html.index('id="hist-workouts"') :])

    assert f"{_day(1)} · Garmin trail run 61 min 10.5 km" in workouts.replace("&middot;", "·")
    assert f"{_day(2)} · Oura yoga 33 min -" in workouts.replace("&middot;", "·")


def test_the_metric_select_keeps_the_device_filter_and_window(two_devices):
    html = two_devices.get("/wearables?source=garmin&weeks=4").text

    target = re.search(r'data-navigate="([^"]+)" class="metric-select"', html).group(1)
    assert target.replace("&amp;", "&") == "/wearables/{value}?source=garmin&weeks=4#metric-content"


def test_workouts_are_limited_to_the_chosen_window(two_devices):
    _execute(
        (
            "INSERT INTO wearable_workouts (source, source_id, date, activity, duration_minutes) VALUES (?, ?, ?, ?, ?)",
            ("garmin", "g-old", _day(40), "long ride", 120),
        )
    )

    def workouts(query: str) -> str:
        html = two_devices.get(f"/wearables?{query}").text
        return _text(html[html.index('id="hist-workouts"') :])

    four_weeks, twelve_weeks = workouts("weeks=4"), workouts("weeks=12")
    assert "long ride" not in four_weeks
    assert "trail run" in four_weeks
    assert f"{_day(40)} · Garmin long ride 120 min" in twelve_weeks.replace("&middot;", "·")


def test_the_all_view_names_the_device_on_each_daily_and_monthly_history_row(two_devices):
    html = two_devices.get("/wearables").text
    daily = _text(html[html.index('id="hist-daily"') : html.index('id="hist-monthly"')]).replace("&middot;", "·")
    monthly = _text(html[html.index('id="hist-monthly"') : html.index('id="hist-workouts"')]).replace("&middot;", "·")

    assert f"{_day(0)} · Oura 80 70" in daily
    assert f"{_day(0)} · Garmin 10 20" in daily
    assert f"{_month(1)} · Oura 82" in monthly
    assert f"{_month(1)} · Garmin 21" in monthly


def test_the_navigation_names_the_wearables_page(auth_client):
    html = auth_client.get("/").text

    assert '<a href="/wearables" class="">Wearables</a>' in html
    assert 'href="/oura"' not in html


def test_a_metric_a_device_has_no_values_for_draws_no_series_and_shows_the_empty_state(two_devices):
    _execute(("UPDATE wearable_monthly SET activity_score = 75 WHERE source = 'oura' AND month = ?", (_month(1),)))

    all_view = two_devices.get("/wearables/activity").text
    garmin_view = two_devices.get("/wearables/activity?source=garmin").text

    assert [series["label"] for series in _monthly_series(all_view)] == ["Oura"]
    assert 'id="monthlyChart"' not in garmin_view
    assert "No monthly data yet." in garmin_view


def test_a_garmin_reading_of_several_words_reads_as_words(two_devices):
    _execute(
        (
            "INSERT INTO wearable_fitness (date, source, metric, value, label) VALUES (?, 'garmin', ?, ?, ?)",
            (_day(1), "load_balance", None, "aerobic_high_shortage"),
        )
    )

    page = _text(two_devices.get("/wearables").text)

    assert f"aerobic high shortage Load balance {_day(1)}" in page


@pytest.mark.parametrize(("seconds", "shown"), [(270.0, "4:30"), (299.6, "5:00"), (305.0, "5:05")])
def test_the_lactate_threshold_pace_shows_as_minutes_and_seconds_per_km(two_devices, seconds, shown):
    _execute(
        (
            "INSERT INTO wearable_fitness (date, source, metric, value, label) VALUES (?, 'garmin', ?, ?, ?)",
            (_day(3), "lactate_threshold_pace", seconds, None),
        )
    )

    page = _text(two_devices.get("/wearables").text)

    assert f"{shown} /km Lactate threshold pace {_day(3)}" in page


def test_the_oura_sync_button_shows_only_where_oura_is_shown(two_devices):
    _execute(
        (
            "INSERT INTO integrations (provider, client_id, client_secret_enc, status) "
            "VALUES ('oura', 'client', 'secret', 'connected')",
            (),
        )
    )

    assert 'action="/oura/api-sync"' in two_devices.get("/wearables").text
    assert 'action="/oura/api-sync"' in two_devices.get("/wearables?source=oura").text
    assert 'action="/oura/api-sync"' not in two_devices.get("/wearables?source=garmin").text


def test_saving_a_month_returns_to_the_same_device_and_window(two_devices):
    html = two_devices.get("/wearables?source=garmin&weeks=4").text
    action = re.search(r'<form method="POST" action="([^"]+)"[^>]*>\s*<div class="grid">', html).group(1)
    response = _post(two_devices, action.replace("&amp;", "&"), {"month": _month(1), "source": "oura"})

    assert response.headers["location"].startswith("/wearables?source=garmin&weeks=4&msg=")


@pytest.mark.parametrize("query", ["source=fitbit&weeks=5", "source=all", "weeks=abc", ""])
def test_saving_a_month_drops_a_view_the_page_does_not_offer(two_devices, query):
    response = _post(two_devices, f"/wearables/save?{query}", {"month": _month(1), "source": "oura"})

    assert response.headers["location"].startswith("/wearables?msg=")


def test_a_refused_month_also_returns_to_the_same_device_and_window(two_devices):
    response = _post(two_devices, "/wearables/save?source=oura&weeks=26", {"month": "May", "source": "oura"})

    assert response.headers["location"].startswith("/wearables?source=oura&weeks=26&err=")


def _connect(provider: str) -> None:
    _execute(
        (
            "INSERT INTO integrations (provider, client_id, client_secret_enc, status) VALUES (?, '', '', 'connected')",
            (provider,),
        )
    )


def _month_form_choice(html: str) -> str:
    select = html[html.index('<select name="source">') :]
    return re.search(r'<option value="(\w+)" selected', select[: select.index("</select>")]).group(1)


@pytest.mark.parametrize(("primary", "viewed"), [("oura", "garmin"), ("garmin", "oura")])
def test_the_month_form_chooses_the_device_being_viewed(two_devices, primary, viewed):
    _execute(("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', ?)", (primary,)))

    assert _month_form_choice(two_devices.get(f"/wearables?source={viewed}").text) == viewed
    assert _month_form_choice(two_devices.get("/wearables").text) == primary


def test_deleting_a_month_returns_to_the_same_device_and_window(two_devices):
    response = _post(two_devices, "/wearables/delete?source=garmin&weeks=4", {"month": _month(1), "source": "garmin"})

    assert response.headers["location"].startswith("/wearables?source=garmin&weeks=4&msg=")
    assert _rows("SELECT source FROM wearable_monthly WHERE month = ?", (_month(1),)) == [{"source": "oura"}]


@pytest.mark.parametrize("data", [{"month": "May", "source": "garmin"}, {"month": "1999-01", "source": "garmin"}])
def test_a_refused_delete_also_returns_to_the_same_device_and_window(two_devices, data):
    response = _post(two_devices, "/wearables/delete?source=oura&weeks=26", data)

    assert response.headers["location"].startswith("/wearables?source=oura&weeks=26&err=")


def test_the_garmin_sync_button_shows_where_garmin_is_shown_once_connected(two_devices):
    sync = 'action="/settings/garmin/sync'
    assert sync not in two_devices.get("/wearables?source=garmin").text

    _connect("garmin")

    assert sync in two_devices.get("/wearables").text
    assert (
        'action="/settings/garmin/sync?source=garmin&amp;weeks=4"'
        in two_devices.get("/wearables?source=garmin&weeks=4").text
    )
    assert sync not in two_devices.get("/wearables?source=oura").text


def test_garmin_sync_from_the_wearables_page_queues_the_settings_job_and_returns_to_the_view(two_devices):
    _connect("garmin")
    data = {"job_nonce": "c" * 32, "back": "wearables"}
    response = _post(two_devices, "/settings/garmin/sync?source=garmin&weeks=4", data)

    location = response.headers["location"]
    job = _rows("SELECT id, kind FROM jobs")
    assert [row["kind"] for row in job] == ["garmin_sync"]
    assert location.startswith(f"/wearables?source=garmin&weeks=4&job_id={job[0]['id']}&msg=")
    assert "Garmin sync queued." in location.replace("+", " ")
    page = two_devices.get(location).text
    assert f'id="job-status-{job[0]["id"]}"' in page


def test_garmin_sync_from_the_wearables_page_reports_a_missing_connection_there(two_devices):
    response = _post(two_devices, "/settings/garmin/sync?source=garmin", {"job_nonce": "d" * 32, "back": "wearables"})

    assert response.headers["location"].startswith("/wearables?source=garmin&err=")
    assert _rows("SELECT id FROM jobs") == []
