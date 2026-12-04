"""The dashboard's life scores section: the latest assessment first, with what
changed, and a form that adds to a date instead of overwriting it (#196)."""

import json
import re
import sqlite3
from datetime import date, timedelta

import pytest

from app.db import LIFE_AREAS
from tests.helpers import csrf_token, user_db_path

# Why: recent past days, since a future day never leads the section (#240) and History shows only the window.
LATEST = (date.today() - timedelta(days=7)).isoformat()
PREVIOUS = (date.today() - timedelta(days=14)).isoformat()


@pytest.fixture
def scores():
    conn = sqlite3.connect(user_db_path())
    saved = conn.execute("SELECT * FROM life_scores").fetchall()
    conn.execute("DELETE FROM life_scores")
    conn.commit()
    yield conn
    conn.execute("DELETE FROM life_scores")
    if saved:
        conn.executemany(f"INSERT INTO life_scores VALUES ({', '.join('?' * len(saved[0]))})", saved)
    conn.commit()
    conn.close()


def _assess(conn, day, power=None, diagnostic="", priorities="", **areas):
    values = {"date": day, "power_level": power, "diagnostic": diagnostic, "priorities": priorities, **areas}
    conn.execute(
        f"INSERT INTO life_scores ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )
    conn.commit()


def _section(client) -> str:
    html = client.get("/").text
    return html[html.index('id="life-scores"') :]


def test_the_section_leads_with_the_latest_assessment_and_what_changed(auth_client, scores):
    _assess(scores, PREVIOUS, power=8.0, **dict.fromkeys(LIFE_AREAS, 6))
    _assess(
        scores,
        LATEST,
        power=7.0,
        diagnostic="Sleep slipped <again>.",
        priorities="One talk,\nthen rest.",
        **{**dict.fromkeys(LIFE_AREAS, 6), "health": 8, "family": 4},
    )
    section = _section(auth_client)
    head = section[section.index("life-latest") :]
    assert LATEST in head and "7.0" in head
    assert "-1.0" in head and f"since {PREVIOUS}" in head
    rows = re.findall(r'<li class="life-area">(.*?)</li>', section, re.S)
    assert len(rows) == len(LIFE_AREAS)
    by_label = {re.search(r"<span>(.*?)</span>", row).group(1): row for row in rows}
    assert "+2" in by_label["Health"] and "-2" in by_label["Family"]
    assert 'is-flat">=<' in by_label["Work"]
    assert "Sleep slipped &lt;again&gt;." in section, "the person's own text, escaped"
    assert "One talk,\nthen rest." in section


def test_the_areas_use_the_names_goals_uses(auth_client, scores):
    _assess(scores, LATEST, **dict.fromkeys(LIFE_AREAS, 6))
    section = _section(auth_client)
    assert "<span>Life Planning</span>" in section and "<span>Social Life</span>" in section


def test_a_first_assessment_shows_no_change(auth_client, scores):
    _assess(scores, LATEST, power=7.0, **dict.fromkeys(LIFE_AREAS, 6))
    section = _section(auth_client)
    assert "since" not in section[section.index("life-latest") : section.index("life-area-list")]


def test_an_unchanged_power_level_says_so(auth_client, scores):
    _assess(scores, PREVIOUS, power=7.0)
    _assess(scores, LATEST, power=7.0)
    head = _section(auth_client)
    assert f"No change since {PREVIOUS}" in head and "+0.0" not in head


def test_a_missing_area_is_a_gap_not_a_zero(auth_client, scores):
    _assess(scores, LATEST, power=7.0, health=8)
    html = auth_client.get("/").text
    datasets = json.loads(re.search(r"createRadarChart\('radarChart', .*?, (\[.*?\])\);", html, re.S).group(1))
    assert datasets[0]["data"][LIFE_AREAS.index("health")] == 8
    assert datasets[0]["data"][LIFE_AREAS.index("family")] is None


def test_a_note_on_a_new_date_does_not_displace_the_scores(auth_client, scores):
    _assess(scores, PREVIOUS, power=8.0, **dict.fromkeys(LIFE_AREAS, 6))
    _assess(scores, LATEST, priorities="Only a note.")
    section = _section(auth_client)
    card = section[section.index("life-latest") : section.index("life-trend-header")]
    assert PREVIOUS in card and "8.0" in card, "the card keeps the newest row that has scores"
    assert "Only a note." in section, "the note still shows in History"


def test_a_note_alone_with_null_text_beside_it_shows_cleanly(auth_client, scores):
    _assess(scores, LATEST, power=5.0)
    scores.execute("UPDATE life_scores SET diagnostic = NULL, priorities = 'A plan' WHERE date = ?", (LATEST,))
    scores.commit()
    assert "None" not in _section(auth_client).split("<summary>History")[1].split("</details>")[0].replace("&#", "")


def test_text_in_a_score_column_does_not_take_the_dashboard_down(auth_client, scores):
    _assess(scores, PREVIOUS, health=6)
    _assess(scores, LATEST, health="high")
    assert auth_client.get("/").status_code == 200


def test_a_power_level_of_zero_is_shown(auth_client, scores):
    _assess(scores, LATEST, power=0.0)
    section = _section(auth_client)
    assert re.search(r'class="life-power">\s*0\.0\s*<', section)


def test_with_no_assessment_the_form_is_open(auth_client, scores):
    section = _section(auth_client)
    assert "life-latest" not in section
    assert re.search(r"<details[^>]* open>\s*<summary>New assessment", section)


def test_the_form_adds_to_a_date_and_leaves_older_metrics_alone(auth_client, scores):
    scores.execute(
        "INSERT INTO life_scores (date, health, weight, revenue, diagnostic) VALUES (?, 6, 80.5, 100, 'Kept')",
        (LATEST,),
    )
    scores.commit()
    response = auth_client.post(
        "/life-scores/save",
        data={
            "date": LATEST,
            "family": "4",
            "health": "",
            "diagnostic": "",
            "_csrf_token": csrf_token(auth_client, "/"),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303 and "#life-scores" in response.headers["location"]
    stored = scores.execute(
        "SELECT health, family, weight, revenue, diagnostic FROM life_scores WHERE date = ?", (LATEST,)
    ).fetchone()
    assert stored == (6, 4, 80.5, 100, "Kept")


def test_an_empty_form_is_refused(auth_client, scores):
    response = auth_client.post(
        "/life-scores/save",
        data={"date": LATEST, "_csrf_token": csrf_token(auth_client, "/")},
        follow_redirects=False,
    )
    assert "err=" in response.headers["location"]
    assert scores.execute("SELECT COUNT(*) FROM life_scores").fetchone()[0] == 0
