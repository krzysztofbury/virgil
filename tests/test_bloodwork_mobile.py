"""The mobile Blood Work list shows the value, the status and the direction.

The full matrix is Marker, Unit, Ref, then one column per test date. On a phone
those three metadata columns fill the viewport, so every value and the chart
action sat off-screen inside a scroll container with no visible affordance.
"""

import json
import re
import sqlite3
from datetime import date, timedelta

from app.routers.bloodwork import marker_summary
from tests.helpers import user_db_path


def test_summary_takes_the_latest_date_and_the_signed_change():
    summary = marker_summary(
        {
            "2026-01-10": {"value": 5.0, "value_text": "", "flag": ""},
            "2026-06-10": {"value": 5.4, "value_text": "", "flag": "H"},
        }
    )
    assert summary["date"] == "2026-06-10"
    assert summary["value"] == "5.4"
    assert summary["flag"] == "H"
    assert summary["previous"] == "5.0", "a value keeps the precision the marker is reported in"
    assert summary["change"] == "+0.4"
    assert summary["direction"] == "up"


def test_summary_ignores_a_result_dated_after_today():
    """A typo ahead of today must not replace the real latest result (#252)."""
    yesterday, today, tomorrow = (date.today() + timedelta(days=offset) for offset in (-1, 0, 1))
    summary = marker_summary(
        {
            yesterday.isoformat(): {"value": 5.0, "value_text": "", "flag": ""},
            today.isoformat(): {"value": 5.4, "value_text": "", "flag": "H"},
            tomorrow.isoformat(): {"value": 9.9, "value_text": "", "flag": "H"},
        },
        {"ref_low": 4.0, "ref_high": 5.2},
    )
    assert (summary["date"], summary["value"], summary["previous"]) == (today.isoformat(), "5.4", "5.0")
    assert (summary["change"], summary["direction"], summary["trend"]) == ("+0.4", "up", "worse")


def test_precision_follows_the_reference_range():
    """HbA1c 5.0 against a 5.6 limit printed as "5" hid how close it is."""
    summary = marker_summary(
        {"2026-06-10": {"value": 5.0, "value_text": "", "flag": ""}}, {"ref_low": 4.0, "ref_high": 5.6}
    )
    assert summary["value"] == "5.0"
    whole = marker_summary(
        {
            "2026-01-10": {"value": 330.0, "value_text": "", "flag": ""},
            "2026-06-10": {"value": 900.0, "value_text": "", "flag": ""},
        },
        {"ref_low": 300.0, "ref_high": 1000.0},
    )
    assert (whole["previous"], whole["value"], whole["change"]) == ("330", "900", "+570")


def _trend(before, after, low=None, high=None):
    return marker_summary(
        {
            "2026-01-10": {"value": before, "value_text": "", "flag": ""},
            "2026-06-10": {"value": after, "value_text": "", "flag": ""},
        },
        {"ref_low": low, "ref_high": high},
    )["trend"]


def test_the_trend_says_whether_a_move_is_good_news_for_that_marker():
    assert _trend(121, 142, 0, 100) == "worse", "LDL rising further above its range"
    assert _trend(142, 121, 0, 100) == "better", "LDL falling back towards its range"
    assert _trend(22, 41, 30, 100) == "better", "vitamin D rising into its range"
    assert _trend(35, 25, 30, 100) == "worse", "vitamin D falling out of its range"
    assert _trend(96, 88, 30, 400) == "", "moving about inside the range is not news"
    assert _trend(96, 88) == "", "no range, no judgement"
    assert _trend(50, 50, 30, 100) == ""


def test_summary_drops_the_change_for_a_text_result():
    """A text result ("negative", "traces") has no direction to report.

    blood_results.value is REAL NOT NULL, so a text result still carries a
    number (usually 0). value_text is the only honest signal that the number is
    not the result, so the guard reads it - `value is None` never happens here.
    """
    summary = marker_summary(
        {
            "2026-01-10": {"value": 0.0, "value_text": "negative", "flag": ""},
            "2026-06-10": {"value": 0.0, "value_text": "positive", "flag": "H"},
        }
    )
    assert summary["value"] == "positive"
    assert summary["change"] == ""


def test_bloodwork_page_renders_a_mobile_list(auth_client):
    conn = sqlite3.connect(user_db_path())
    try:
        marker_id = conn.execute(
            "INSERT INTO blood_markers (category, name, unit, ref_low, ref_high, display_order) "
            "VALUES ('ZZ Mobile', 'ZZ Ferritin', 'ng/ml', 30, 400, 900)"
        ).lastrowid
        conn.execute(
            "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?, '2026-02-01', 42.0, '')",
            (marker_id,),
        )
        conn.execute(
            "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?, '2026-07-01', 55.5, '')",
            (marker_id,),
        )
        conn.commit()
    finally:
        conn.close()

    html = auth_client.get("/bloodwork").text
    assert 'class="bw-list on-mobile"' in html, "no mobile result list rendered"
    assert "ZZ Ferritin" in html
    assert "55.5" in html
    assert "from 42.0" in html and "+13.5" in html, "the change and what it is from must be shown"
    assert "bw-trend-neutral" in html, "a move inside the range is neither good nor bad"
    assert "on-desktop" in html, "the full matrix must stay, switched off on a phone"
    assert "All results" in html, "the matrix must stay reachable on a phone"
    from pathlib import Path

    template = Path("app/templates/bloodwork.html").read_text(encoding="utf-8")
    assert template.count("<thead>") == 1, "the matrix markup is duplicated instead of shared"
    assert template.count("results_matrix(") == 3, "expected one macro definition and two call sites"


def test_a_marker_tested_once_shows_its_value_and_no_change(auth_client):
    conn = sqlite3.connect(user_db_path())
    try:
        once = conn.execute(
            "INSERT INTO blood_markers (category, name, unit, ref_low, ref_high, display_order) "
            "VALUES ('ZZ Mobile', 'ZZ Once', 'ng/ml', 30, 400, 901)"
        ).lastrowid
        never = conn.execute(
            "INSERT INTO blood_markers (category, name, unit, ref_low, ref_high, display_order) "
            "VALUES ('ZZ Mobile', 'ZZ Never', 'ng/ml', 30, 400, 902)"
        ).lastrowid
        conn.execute(
            "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?, '2026-02-01', 77.5, '')", (once,)
        )
        conn.commit()
    finally:
        conn.close()

    try:
        response = auth_client.get("/bloodwork/ZZ Mobile")
    finally:
        conn = sqlite3.connect(user_db_path())
        conn.execute("DELETE FROM blood_results WHERE marker_id IN (?, ?)", (once, never))
        conn.execute("DELETE FROM blood_markers WHERE id IN (?, ?)", (once, never))
        conn.commit()
        conn.close()
    assert response.status_code == 200
    rows = response.text[response.text.index('class="bw-list on-mobile"') :]
    once_row = rows[rows.index("ZZ Once") : rows.index("</li>", rows.index("ZZ Once"))]
    never_row = rows[rows.index("ZZ Never") : rows.index("</li>", rows.index("ZZ Never"))]
    assert "77.5" in once_row
    assert "from" not in once_row and "bw-trend" not in once_row, "one result has nothing to compare with"
    assert '<span class="text-muted">-</span>' in never_row, "a marker without results shows a dash"


def _today_and_a_stray_tomorrow():
    today, tomorrow = (date.today() + timedelta(days=offset) for offset in (0, 1))
    conn = sqlite3.connect(user_db_path())
    try:
        marker_id = conn.execute(
            "INSERT INTO blood_markers (category, name, unit, ref_low, ref_high, display_order) "
            "VALUES ('ZZ Future', 'ZZ Glucose', 'mg/dl', 70, 99, 903)"
        ).lastrowid
        conn.execute(
            "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?, ?, 85.5, '')",
            (marker_id, today.isoformat()),
        )
        future_id = conn.execute(
            "INSERT INTO blood_results (marker_id, date, value, flag) VALUES (?, ?, 321.5, 'H')",
            (marker_id, tomorrow.isoformat()),
        ).lastrowid
        conn.commit()
    finally:
        conn.close()
    return marker_id, future_id, today.isoformat(), tomorrow.isoformat()


def test_the_matrix_has_no_column_for_a_result_dated_after_today(auth_client):
    """A stray row dated tomorrow showed up as the newest column (#308)."""
    _, _, today, tomorrow = _today_and_a_stray_tomorrow()

    html = auth_client.get("/bloodwork").text

    header = html[html.index("<thead>") : html.index("</thead>")]
    assert f"<th>{today}</th>" in header
    assert tomorrow not in header
    phone_list = html[html.index('class="bw-list on-mobile"') :]
    glucose = phone_list[phone_list.index("ZZ Glucose") : phone_list.index("</li>", phone_list.index("ZZ Glucose"))]
    assert "85.5" in glucose and "321.5" not in glucose, "the phone list shows today's value"


def test_the_chart_ends_today_while_the_future_row_stays_correctable(auth_client):
    """The chart stops at today's point; the row ahead stays in the correction list to fix it (#308)."""
    marker_id, future_id, today, tomorrow = _today_and_a_stray_tomorrow()

    html = auth_client.get(f"/bloodwork/ZZ Future?marker={marker_id}").text

    labels = re.search(r"createLineChart\('bloodChart',\s*(\[.*?\])", html).group(1)
    values = re.search(r"data: (\[.*?\])", html).group(1)
    assert (json.loads(labels), json.loads(values)) == ([today], [85.5])
    corrections = html[html.index('id="marker-results"') :]
    assert f'action="/bloodwork/result/{future_id}/edit"' in corrections
    assert f'value="{tomorrow}"' in corrections
