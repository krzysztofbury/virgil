"""Hosted MCP endpoint (/mcp): the API-key gate and a real tool call over Streamable HTTP."""

import importlib
import json
import socket
import subprocess
import sys
import time
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from mcp_server import virgil_mcp

KEY = {"X-API-Key": "test-key-123"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _rpc(client: TestClient, method: str, params: dict | None = None, headers: dict = KEY):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", headers={**MCP_HEADERS, **headers}, json=body)


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}], ids=["missing", "wrong"])
def test_mcp_refuses_request_without_valid_key(client, headers):
    resp = _rpc(client, "tools/list", headers=headers)
    assert resp.status_code == 401
    assert "result" not in resp.text


def test_mcp_tool_write_lands_in_api_user_db(auth_client, client, monkeypatch):
    # Why: production reaches the REST API over loopback; here the same seam points at the in-process app.
    rest = TestClient(app, headers=KEY)
    rest.portal = client.portal
    monkeypatch.setattr(virgil_mcp, "_client", rest)

    init = _rpc(
        client,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
    )
    assert init.status_code == 200, init.text
    assert init.json()["result"]["serverInfo"]["name"] == "virgil"

    day = (date.today() - timedelta(days=3)).isoformat()
    call = _rpc(client, "tools/call", {"name": "log_measurements", "arguments": {"date": day, "weight": 81.5}})
    assert call.status_code == 200, call.text
    assert call.json()["result"]["isError"] is False, call.text

    stored = auth_client.get("/api/measurements", headers=KEY).json()["measurements"]
    assert [row["weight"] for row in stored if row["date"] == day] == [81.5]


@pytest.mark.parametrize(
    ("host", "port", "url"),
    [
        ("0.0.0.0", 8123, "http://127.0.0.1:8123"),
        ("::", 9443, "http://[::1]:9443"),
        ("::1", 9000, "http://[::1]:9000"),
        ("192.0.2.8", 9000, "http://192.0.2.8:9000"),
    ],
)
def test_hosted_mcp_tool_client_follows_bind_host_and_port(monkeypatch, host, port, url):
    """Tool calls used to dial 127.0.0.1:8123 no matter how the app was bound."""
    import app.mcp_endpoint as endpoint

    previous = virgil_mcp._client
    monkeypatch.setattr("app.config.HOST", host)
    monkeypatch.setattr("app.config.PORT", port)
    try:
        importlib.reload(endpoint)
        assert str(virgil_mcp._client.base_url).rstrip("/") == url
    finally:
        current = virgil_mcp._client
        virgil_mcp.use_client(previous)
        if current is not previous:
            current.close()


def test_freedom_tools_write_through_the_freedom_paths_and_the_no_porn_names_are_gone(auth_client, client, monkeypatch):
    from tests.helpers import track_porn

    monkeypatch.setattr("app.config.API_SENSITIVE", True)
    rest = TestClient(app, headers=KEY)
    rest.portal = client.portal
    monkeypatch.setattr(virgil_mcp, "_client", rest)
    track_porn()
    old_day = (date.today() - timedelta(days=61)).isoformat()
    new_day = (date.today() - timedelta(days=62)).isoformat()

    calls = (
        # Why: an empty habit means the first tracked one.
        ("log_freedom_day", {"habit": "", "date": old_day, "slipped": True, "amount": 9}),
        ("log_freedom_day", {"habit": "porn", "date": new_day, "slipped": False, "note": "ZZ clean"}),
    )
    tools = {tool["name"] for tool in _rpc(client, "tools/list").json()["result"]["tools"]}
    assert "log_freedom_day" in tools
    assert not tools & {"log_feniks_day", "delete_feniks_day", "update_feniks_config"}, "removed in #215"
    assert "get_noporn" not in tools and "get_freedom_history" in tools, "removed after 0.10.0 (#218)"
    try:
        for name, arguments in calls:
            call = _rpc(client, "tools/call", {"name": name, "arguments": arguments})
            assert call.status_code == 200, call.text
            assert call.json()["result"]["isError"] is False, call.text

        history = _rpc(client, "tools/call", {"name": "get_freedom_history", "arguments": {"days": 90}})
        assert history.json()["result"]["isError"] is False, history.text
        rows = json.loads(history.json()["result"]["content"][0]["text"])["days"]
        days = {row["date"]: row for row in rows}
        assert (days[old_day]["slipped"], days[old_day]["amount"]) == (1, 9)
        assert (days[new_day]["slipped"], days[new_day]["note"]) == (0, "ZZ clean")
    finally:
        for day in (old_day, new_day):
            auth_client.delete(f"/api/freedom/porn/days/{day}", headers=KEY)


def test_get_health_reports_a_red_healthz_as_data_beside_a_green_livez(client, monkeypatch):
    """A 503 from /healthz is the answer, not a tool failure: the agent needs both codes."""
    rest = TestClient(app, headers=KEY)
    rest.portal = client.portal
    monkeypatch.setattr(virgil_mcp, "_client", rest)

    def health() -> dict:
        result = _rpc(client, "tools/call", {"name": "get_health", "arguments": {}}).json()["result"]
        assert result["isError"] is False, result
        return json.loads(result["content"][0]["text"])

    assert health() == {
        "livez": {"status_code": 200, "body": {"status": "live"}},
        "healthz": {"status_code": 200, "body": {"status": "ok"}},
    }

    monkeypatch.setattr(app.state, "migration_failures", ["broken-user.db"], raising=False)
    assert health() == {
        "livez": {"status_code": 200, "body": {"status": "live"}},
        "healthz": {"status_code": 503, "body": {"status": "degraded"}},
    }


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1", "127.0.0.2"])
def test_local_http_cli_refuses_non_loopback_host(host, capsys):
    with pytest.raises(SystemExit) as exc:
        virgil_mcp.main(["--http", "--host", host])
    assert exc.value.code == 2
    assert "loopback" in capsys.readouterr().err


def test_local_http_cli_serves_stateless_loopback_and_enforces_transport_security():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_server.virgil_mcp", "--http", "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
    }
    try:
        deadline = time.monotonic() + 10.0
        resp = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError(f"virgil_mcp exited early ({proc.returncode}): {proc.stderr.read()}")
            try:
                resp = httpx.post(url, headers=MCP_HEADERS, json=init_body, timeout=1.0)
                break
            except httpx.ConnectError:
                time.sleep(0.05)
        assert resp is not None, "virgil_mcp --http did not accept connections within 10s"
        assert resp.status_code == 200, resp.text
        assert resp.json()["result"]["serverInfo"]["name"] == "virgil"
        assert "mcp-session-id" not in resp.headers

        tools = httpx.post(
            url,
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            timeout=2.0,
        )
        assert tools.status_code == 200, tools.text
        assert len(tools.json()["result"]["tools"]) > 0

        bad_host = httpx.post(
            url,
            headers={**MCP_HEADERS, "Host": f"evil.example:{port}"},
            json=init_body,
            timeout=2.0,
        )
        assert bad_host.status_code == 421

        evil_origin = httpx.post(
            url,
            headers={**MCP_HEADERS, "Origin": "https://evil.example"},
            json=init_body,
            timeout=2.0,
        )
        assert evil_origin.status_code == 403
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate(timeout=5)
