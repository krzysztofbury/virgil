"""The private QNAP stack (#380) stays private, and its files agree with each other.

Its addresses are literal in two files, because Container Station's editor
substitutes nothing, so one edited alone would break ingress or proxy trust.
"""

import ipaddress
import json
import re
from pathlib import Path

import pytest
import yaml

QNAP = Path(__file__).resolve().parent.parent / "infra" / "qnap"
COMPOSE = QNAP / "compose.yaml"


@pytest.fixture(scope="module")
def stack() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


@pytest.fixture(scope="module")
def serve() -> dict:
    return json.loads((QNAP / "tailscale" / "serve.json").read_text())


def _address(stack: dict, service: str) -> str:
    return stack["services"][service]["networks"]["ingress"]["ipv4_address"]


def test_container_station_can_run_the_file_as_pasted(stack):
    assert "$" not in COMPOSE.read_text(), "the editor substitutes no variables"
    for name, service in stack["services"].items():
        assert "env_file" not in service, f"{name}: the editor reads no .env"
        assert "build" not in service, f"{name}: there is no checkout on the NAS"
        for volume in service["volumes"]:
            assert volume["source"].startswith("/share/"), f"{name}: the editor has no project directory"


def test_nothing_is_published_and_no_container_controls_docker(stack):
    for name, service in stack["services"].items():
        assert "ports" not in service, f"{name} opens a port on the home network"
        assert "network_mode" not in service, f"{name} must stay on the stack's own networks"
        assert not any("docker.sock" in volume["source"] for volume in service["volumes"]), name
        assert re.search(r"@sha256:[0-9a-f]{64}$", service["image"]), f"{name} must run a pinned digest"
        assert service["restart"] == "always", f"{name} must come back after a NAS restart"


def test_neither_container_gets_root_or_extra_rights(stack):
    for name, service in stack["services"].items():
        assert not service.get("privileged"), name
        assert "cap_add" not in service, name
        assert service["cap_drop"] == ["ALL"], name
        assert "no-new-privileges:true" in service["security_opt"], name
    assert stack["services"]["tailscale"]["user"] == "1000:1000", "the image's own user is root"
    assert "user" not in stack["services"]["virgil"], "the image's own user is uid 1000"


def test_the_stack_is_not_mistaken_for_an_older_one_on_the_same_nas(stack):
    assert stack["name"] == "virgil-tailnet", "a folder named virgil already is the project virgil"
    for name, service in stack["services"].items():
        for volume in service["volumes"]:
            assert volume["source"].startswith("/share/Container/virgil-tailnet/"), name


def test_virgil_listens_only_where_tailscale_is_the_one_peer(stack):
    ingress = stack["networks"]["ingress"]
    assert ingress["internal"] is True
    subnet = ipaddress.ip_network(ingress["ipam"]["config"][0]["subnet"])
    virgil = stack["services"]["virgil"]
    address = _address(stack, "virgil")
    assert ipaddress.ip_address(address) in subnet
    assert ipaddress.ip_address(_address(stack, "tailscale")) in subnet
    assert virgil["environment"]["VIRGIL_HOST"] == address
    assert f"http://{address}:8123/livez" in virgil["healthcheck"]["test"][-1]


def test_only_the_tailscale_container_may_name_the_client(stack):
    environment = stack["services"]["virgil"]["environment"]
    assert environment["FORWARDED_ALLOW_IPS"] == _address(stack, "tailscale")
    assert environment["VIRGIL_TRUST_CLOUDFLARE_HEADERS"] == "false"
    assert environment["VIRGIL_TRUSTED_PROXY_IPS"] == ""


def test_tailscale_serves_virgil_over_https_to_the_tailnet_only(stack, serve):
    site = "${TS_CERT_DOMAIN}:443"
    assert serve["TCP"] == {"443": {"HTTPS": True}}
    assert serve["Web"] == {site: {"Handlers": {"/": {"Proxy": f"http://{_address(stack, 'virgil')}:8123"}}}}
    assert not any(serve["AllowFunnel"].values()), "Funnel would make the address public"


def test_the_tailscale_login_survives_a_recreated_container(stack):
    tailscale = stack["services"]["tailscale"]
    assert tailscale["environment"]["TS_AUTH_ONCE"] == "true"
    assert tailscale["environment"]["TS_STATE_DIR"] in {volume["target"] for volume in tailscale["volumes"]}
