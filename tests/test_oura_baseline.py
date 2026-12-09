"""Readiness against its own recent baseline, by rule and not by prose.

The page opened on six equal KPI cards and two charts, with nothing saying
whether today is different from the last week. By decision this states numbers
and one rule-derived word: no generated advice, no LLM call.
"""

import pytest

from app.services.oura_baseline import BASELINE_DAYS, BASELINE_TOLERANCE, readiness_baseline


def _rows(*scores):
    return [{"readiness_score": s} for s in scores]


def test_steady_inside_the_tolerance():
    result = readiness_baseline(_rows(70, 72, 71), 72)
    assert result["baseline"] == 71
    assert result["delta"] == 1
    assert result["status"] == "steady"


def test_above_and_below_the_tolerance():
    assert readiness_baseline(_rows(70, 70, 70), 70 + BASELINE_TOLERANCE)["status"] == "above"
    assert readiness_baseline(_rows(70, 70, 70), 70 - BASELINE_TOLERANCE)["status"] == "below"


def test_baseline_uses_at_most_the_window_and_skips_gaps():
    rows = _rows(*([80] * (BASELINE_DAYS + 5)))
    rows.insert(0, {"readiness_score": None})
    result = readiness_baseline(rows, 80)
    assert result["days"] == BASELINE_DAYS, "a missing day must not shrink or pad the window"
    assert result["baseline"] == 80


@pytest.fixture
def only_these_oura_days():
    """Replace every stored wearable_daily row with the given readiness scores, by days ago."""
    import sqlite3
    from datetime import date, timedelta

    from tests.helpers import user_db_path

    conn = sqlite3.connect(user_db_path())
    saved = conn.execute("SELECT * FROM wearable_daily").fetchall()

    def store(scores_by_days_ago: dict[int, int]):
        conn.execute("DELETE FROM wearable_daily")
        conn.executemany(
            "INSERT INTO wearable_daily (date, source, readiness_score) VALUES (?, 'oura', ?)",
            [((date.today() - timedelta(days=ago)).isoformat(), score) for ago, score in scores_by_days_ago.items()],
        )
        conn.commit()

    try:
        yield store
    finally:
        conn.execute("DELETE FROM wearable_daily")
        if saved:
            conn.executemany(f"INSERT INTO wearable_daily VALUES ({','.join('?' * len(saved[0]))})", saved)
        conn.commit()
        conn.close()


def test_page_says_a_first_reading_has_no_baseline_yet(auth_client, only_these_oura_days):
    only_these_oura_days({0: 81})

    response = auth_client.get("/wearables")

    assert response.status_code == 200
    assert 'id="readiness-baseline"' in response.text
    assert "Not enough history yet for a baseline." in response.text
    assert "versus baseline" not in response.text


def test_page_without_todays_reading_shows_no_baseline(auth_client, only_these_oura_days):
    only_these_oura_days({ago: 70 for ago in range(1, BASELINE_DAYS + 1)})

    response = auth_client.get("/wearables")

    assert response.status_code == 200
    assert 'id="readiness-baseline"' not in response.text


def test_page_orders_the_baseline_above_the_charts(auth_client):
    """Needs real rows: the vitals and the baseline only render with data."""
    import sqlite3
    from datetime import date, timedelta

    from tests.helpers import user_db_path

    conn = sqlite3.connect(user_db_path())
    try:
        for offset in range(0, BASELINE_DAYS + 1):
            day = (date.today() - timedelta(days=offset)).isoformat()
            score = 88 if offset == 0 else 70
            conn.execute(
                "INSERT OR REPLACE INTO wearable_daily (date, source, sleep_score, readiness_score, activity_score, steps, "
                "resting_hr, hrv_avg) VALUES (?, 'oura', 80, ?, 75, 8000, 52.0, 45.0)",
                (day, score),
            )
        conn.commit()
    finally:
        conn.close()

    html = auth_client.get("/wearables").text
    baseline = html.index('id="readiness-baseline"')
    for group in ("Sleep", "Activity", "Recovery"):
        assert f">{group}</h4>" in html, "the KPI cards must be grouped"
    assert baseline < html.index('class="vitals-group">Sleep'), "the baseline comes before the cards"
    assert "Compare metrics" in html, "the four-series chart is labelled as a comparison"
    assert html.index("Monthly Trends") < html.index("Compare metrics"), "the default trend comes first"
    assert baseline < html.index("Monthly Trends"), "the baseline comes before every chart"
    # Why: 88 today against a 70 baseline is above it, by rule.
    assert "+18 versus baseline" in html
    assert "above" in html


def test_the_dashboard_states_each_oura_number_against_its_week(auth_client):
    """A 75 says little until it is "+5 vs 7-day avg" (#95)."""
    import sqlite3
    from datetime import date, timedelta

    from tests.helpers import user_db_path

    today = date.today()
    days = [(today - timedelta(days=n)).isoformat() for n in range(0, 8)]
    conn = sqlite3.connect(user_db_path())
    saved = conn.execute(f"SELECT * FROM wearable_daily WHERE date IN ({','.join('?' * len(days))})", days).fetchall()
    conn.execute(f"DELETE FROM wearable_daily WHERE date IN ({','.join('?' * len(days))})", days)
    conn.execute(
        "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, hrv_avg, resting_hr) VALUES (?, 'oura', 80, 75, 40, 52)",
        (days[0],),
    )
    conn.executemany(
        "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, hrv_avg, resting_hr) VALUES (?, 'oura', 80, 70, 45, 52)",
        [(day,) for day in days[1:]],
    )
    conn.commit()
    try:
        page = auth_client.get("/").text
    finally:
        conn.execute(f"DELETE FROM wearable_daily WHERE date IN ({','.join('?' * len(days))})", days)
        if saved:
            columns = len(saved[0])
            conn.executemany(f"INSERT INTO wearable_daily VALUES ({','.join('?' * columns)})", saved)
        conn.commit()
        conn.close()
    oura = page[page.index('<div class="section-title">Oura</div>') :]
    assert "+5 vs 7-day avg" in oura, "readiness against the previous seven days"
    assert "-5 vs 7-day avg" in oura, "HRV below its week"
    assert "+0 vs 7-day avg" in oura, "an unchanged number says so"
