"""Wearable data over REST (/api/wearables/today) and MCP (get_wearable_stats), ADR 0047.

Each account holds synthetic Oura and Garmin days with different values, so a
reader that picks the wrong device, or mixes two devices in one answer, returns
numbers neither device's row holds.
"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import app
from mcp_server import virgil_mcp
from tests.helpers import user_db_path

KEY = {"X-API-Key": "test-key-123"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
TODAY = date.today()


def _day(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _sql(statement: str, params=()) -> None:
    with closing(sqlite3.connect(user_db_path())) as conn:
        conn.execute(statement, params)
        conn.commit()


def _day_row(day: str, source: str, sleep: int, hrv: float, steps: int | None = None) -> None:
    _sql(
        "INSERT INTO wearable_daily (date, source, sleep_score, hrv_avg, steps) VALUES (?, ?, ?, ?, ?)",
        (day, source, sleep, hrv, steps),
    )


def _set_primary(source: str) -> None:
    _sql("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', ?)", (source,))


def _today(client, **params):
    return client.get("/api/wearables/today", headers=KEY, params=params)


def _shown(response) -> tuple:
    assert response.status_code == 200, response.text
    row = response.json()
    return row["source"], row["date"], row["sleep_score"], row["hrv_avg"], row["steps"]


@pytest.fixture
def two_devices(auth_client):
    """Both devices on yesterday and the day before; Oura alone has the day before that."""
    _day_row(_day(3), "oura", 70, 30.0, 7000)
    for days_ago in (1, 2):
        _day_row(_day(days_ago), "oura", 80, 40.0, 8000)
        _day_row(_day(days_ago), "garmin", 50, 70.0)
    return auth_client


@pytest.mark.parametrize(
    ("primary", "expected"),
    [
        (None, ("oura", _day(1), 80, 40.0, 8000)),
        ("oura", ("oura", _day(1), 80, 40.0, 8000)),
        ("garmin", ("garmin", _day(1), 50, 70.0, None)),
    ],
    ids=["unset-means-oura", "oura", "garmin"],
)
def test_today_returns_the_primary_sources_whole_row_for_the_latest_day(two_devices, primary, expected):
    if primary:
        _set_primary(primary)
    assert _shown(_today(two_devices)) == expected


@pytest.mark.parametrize("primary", ["oura", "garmin"])
def test_a_latest_day_only_the_other_device_has_shows_that_devices_whole_row(two_devices, primary):
    other = "garmin" if primary == "oura" else "oura"
    _set_primary(primary)
    _day_row(_day(0), other, 60, 55.0, 4000)

    assert _shown(_today(two_devices)) == (other, _day(0), 60, 55.0, 4000)


def test_an_explicit_source_returns_that_devices_latest_row_whatever_the_primary(two_devices):
    _set_primary("garmin")
    _day_row(_day(0), "garmin", 65, 66.0, 6000)

    assert _shown(_today(two_devices, source="oura")) == ("oura", _day(1), 80, 40.0, 8000)
    assert _shown(_today(two_devices, source="garmin")) == ("garmin", _day(0), 65, 66.0, 6000)


def test_an_explicit_source_without_rows_is_404_and_does_not_fall_back(auth_client):
    _day_row(_day(1), "oura", 80, 40.0)

    response = _today(auth_client, source="garmin")

    assert response.status_code == 404
    assert response.json()["detail"] == "No garmin data"


def test_no_wearable_data_is_404(auth_client):
    response = _today(auth_client)
    assert response.status_code == 404
    assert response.json()["detail"] == "No wearable data"


@pytest.mark.parametrize("source", ["fitbit", "", "Oura", " oura", "oura,garmin"])
def test_an_unknown_source_is_refused(two_devices, source):
    response = _today(two_devices, source=source)
    assert response.status_code == 422, response.text


def test_the_oura_alias_returns_oura_rows_only_with_the_pre_041_names(two_devices):
    _set_primary("garmin")
    _day_row(_day(0), "garmin", 65, 66.0, 6000)

    response = two_devices.get("/api/oura/today", headers=KEY)

    assert response.status_code == 200
    row = response.json()
    assert (row["date"], row["sleep_score"], row["avg_hrv"], row["steps"]) == (_day(1), 80, 40.0, 8000)
    assert "source" not in row and "hrv_avg" not in row


def test_the_oura_alias_is_404_when_only_garmin_has_data(auth_client):
    _day_row(_day(0), "garmin", 65, 66.0)
    assert auth_client.get("/api/oura/today", headers=KEY).status_code == 404


def _rpc(client, method: str, params: dict | None = None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", headers={**MCP_HEADERS, **KEY}, json=body)


@pytest.fixture
def mcp_rest(two_devices, client, monkeypatch):
    """Tool calls reach the in-process REST API, as production reaches it over loopback."""
    rest = TestClient(app, headers=KEY)
    rest.portal = client.portal
    monkeypatch.setattr(virgil_mcp, "_client", rest)
    _set_primary("garmin")
    return client


def _tool_result(client, name: str, arguments: dict) -> dict:
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
    assert _rpc(client, "initialize", init).status_code == 200
    call = _rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert call.status_code == 200, call.text
    result = call.json()["result"]
    assert result["isError"] is False, call.text
    return json.loads(result["content"][0]["text"])


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [({}, ("garmin", 50)), ({"source": "oura"}, ("oura", 80))],
    ids=["primary", "explicit-oura"],
)
def test_hosted_mcp_get_wearable_stats_reaches_the_wearables_endpoint(mcp_rest, arguments, expected):
    row = _tool_result(mcp_rest, "get_wearable_stats", arguments)
    assert (row["source"], row["sleep_score"]) == expected


def test_hosted_mcp_get_oura_stats_still_returns_the_oura_row(mcp_rest):
    row = _tool_result(mcp_rest, "get_oura_stats", {})
    assert (row["sleep_score"], row["avg_hrv"]) == (80, 40.0)


def test_stdio_wrapper_get_wearable_stats_reaches_the_wearables_endpoint(mcp_rest):
    assert (virgil_mcp.get_wearable_stats()["source"], virgil_mcp.get_wearable_stats("oura")["source"]) == (
        "garmin",
        "oura",
    )
    assert virgil_mcp.get_oura_stats()["sleep_score"] == 80


def test_stdio_wrapper_surfaces_an_unknown_source_as_a_tool_error(mcp_rest):
    with pytest.raises(virgil_mcp.ToolError, match="422"):
        virgil_mcp.get_wearable_stats("fitbit")
