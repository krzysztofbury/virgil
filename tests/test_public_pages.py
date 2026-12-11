"""The privacy policy, the terms and Plausible on the public pages (#179)."""

import re

import pytest

from app import config

SCRIPT = "https://plausible.io/js/pa-test.js"
PLAUSIBLE = "https://plausible.io"


def _directives(policy: str) -> dict[str, list[str]]:
    """Each CSP directive's sources, compared as whole tokens."""
    parsed = {}
    for directive in policy.split(";"):
        name, *sources = directive.split()
        parsed[name] = sources
    return parsed


@pytest.fixture
def public(client, monkeypatch):
    monkeypatch.setattr(config, "LANDING_PAGE", True)
    monkeypatch.setattr(config, "CONTACT_EMAIL", "contact@example.com")
    monkeypatch.setattr(config, "OPERATOR_NAME", "Example Operator")
    client.cookies.clear()
    return client


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_the_legal_pages_are_public_and_name_the_operator_from_the_settings(public, path):
    response = public.get(path, follow_redirects=False)
    assert response.status_code == 200
    assert "Example Operator" in response.text


@pytest.mark.parametrize(("language", "heading"), [("en", "Privacy policy"), ("pl", "Polityka prywatności")])
def test_the_privacy_policy_follows_the_language(public, language, heading):
    public.cookies.set("virgil_lang", language)
    assert f"<h1>{heading}</h1>" in public.get("/privacy").text


def test_the_landing_page_links_both(public, auth_client):
    page = public.get("/").text
    assert 'href="/privacy"' in page and 'href="/terms"' in page


def test_plausible_loads_on_public_pages_only_once_set(public, auth_client, monkeypatch):
    for path in ("/", "/privacy", "/terms"):
        assert "plausible" not in public.get(path).text, path

    monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT_URL", SCRIPT)
    for path in ("/", "/privacy", "/terms"):
        response = public.get(path)
        assert f'src="{SCRIPT}"' in response.text, path
        directives = _directives(response.headers["content-security-policy"])
        assert PLAUSIBLE in directives["script-src"] and "'self'" in directives["script-src"]
        assert directives["connect-src"] == ["'self'", PLAUSIBLE]

    signed_in = auth_client.get("/").text
    assert SCRIPT not in signed_in and "plausible-init" not in signed_in
    assert SCRIPT not in auth_client.get("/settings").text


def test_the_privacy_policy_names_the_server_ai_provider_in_use(public, client, monkeypatch):
    from app.services import server_llm

    monkeypatch.setattr(config, "INTERNAL_LLM_MODEL", "xai/grok-4.7")
    monkeypatch.setattr(config, "INTERNAL_LLM_KEY", "env-key-0000")
    assert "currently xAI" in public.get("/privacy").text

    provider = client.portal.call(server_llm.add_provider, "openai", "openai/gpt-5", "openai-key-1111")
    try:
        client.portal.call(server_llm.activate_provider, provider)
        page = public.get("/privacy").text
        assert "currently OpenAI" in page and "currently xAI" not in page
    finally:
        client.portal.call(server_llm.delete_provider, provider)

    monkeypatch.setattr(config, "INTERNAL_LLM_KEY", "")
    assert (
        "currently" not in public.get("/privacy").text.split("model provider the operator chose")[1].split("</li>")[0]
    )


def test_an_unlisted_provider_is_still_named(public, monkeypatch):
    monkeypatch.setattr(config, "INTERNAL_LLM_MODEL", "openrouter/anthropic/claude")
    monkeypatch.setattr(config, "INTERNAL_LLM_KEY", "env-key-0000")
    assert "currently openrouter" in public.get("/privacy").text


def _section(page: str, number: int) -> str:
    """The text of section `number` of a legal page, from its heading to the next one."""
    return page.split(f"<h2>{number}. ")[1].split("<h2>")[0]


@pytest.mark.parametrize("language", ["en", "pl"])
def test_the_privacy_policy_names_garmin_as_a_source_and_a_recipient(public, language):
    public.cookies.set("virgil_lang", language)
    page = public.get("/privacy").text
    assert "Garmin Connect" in _section(page, 2), "what data we process"
    assert "Garmin Würzburg GmbH" in _section(page, 9), "recipients of data"
    assert "Garmin" in _section(page, 10).split("</h2>")[0], "the device section's heading"


@pytest.mark.parametrize(
    ("language", "stated"),
    [
        ("en", ("is never stored", "stored encrypted", "garminconnect", "lowest heart rate", "recovery time")),
        (
            "pl",
            (
                "nie jest nigdzie zapisywane",
                "przechowywane zaszyfrowane",
                "garminconnect",
                "najniższe",
                "czas regeneracji",
            ),
        ),
    ],
)
def test_the_privacy_policy_says_how_garmin_is_connected_and_what_is_read(public, language, stated):
    public.cookies.set("virgil_lang", language)
    body = _section(public.get("/privacy").text, 10).split("</h2>")[1]
    garmin = " ".join(" ".join(part for part in body.split("<p>") if "Garmin" in part).split())
    assert [phrase for phrase in stated if phrase not in garmin] == []


@pytest.mark.parametrize(
    ("language", "stated"),
    [
        ("en", ("Garmin Würzburg GmbH (Germany", "Data Privacy Framework", "Swiss-US", "model contractual clauses")),
        ("pl", ("Garmin Würzburg GmbH (Niemcy", "Data Privacy Framework", "Swiss-US", "modelowe klauzule umowne")),
    ],
)
def test_the_privacy_policy_names_garmin_as_the_recipient_and_no_gdpr_article_for_the_transfer(
    public, language, stated
):
    public.cookies.set("virgil_lang", language)
    transfers = " ".join(_section(public.get("/privacy").text, 11).split())
    garmin = transfers[transfers.index("Garmin") :]
    assert [phrase for phrase in stated if phrase not in garmin] == []
    assert re.search(r"\b49\b|\bart(\.|icle)", transfers, re.IGNORECASE) is None


@pytest.mark.parametrize(("language", "unofficial"), [("en", "unofficial"), ("pl", "nieoficjaln")])
def test_the_terms_say_garmin_is_beta_through_an_unofficial_client(public, language, unofficial):
    public.cookies.set("virgil_lang", language)
    garmin = [item for item in _section(public.get("/terms").text, 6).split("<li>") if "Garmin" in item]
    assert len(garmin) == 1 and "Beta" in garmin[0] and unofficial in garmin[0]
