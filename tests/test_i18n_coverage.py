"""Polish coverage guards (#152): no screen can regress to English.

Templates may not carry unmarked text, page modules may not carry unmarked
sentences, and every HTML page is rendered for a Polish account and checked
for English that has a translation.
"""

import ast
import re
import sqlite3
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

from app.i18n import catalog_path
from app.main import app
from tests.helpers import TEST_EMAIL, TMP

APP = Path(__file__).resolve().parents[1] / "app"
TEMPLATES = APP / "templates"

# Why: the offline page is cached for everyone and the language switch names itself, so both carry both languages.
BILINGUAL_TEMPLATES = {"offline.html", "partials/language_switch.html"}
# Why: the privacy policy and terms are whole documents, one file per reader's language (#179).
BILINGUAL_TEMPLATES |= {f"legal/{page}_{lang}.html" for page in ("privacy", "terms") for lang in ("en", "pl")}

SAME_IN_BOTH = re.compile(
    r"\b(English|Polski|Virgil|A\.N\.D\.Y\.|Oura|WOD|MCP|API|AI|OK|kg|cm|bpm|ms|h|min|kcal|PLN)\b"
)
WORD = re.compile(r"[^\W\d_]{2,}")
_JINJA_TRANS = re.compile(r"{%-?\s*trans\b.*?{%-?\s*endtrans\s*-?%}", re.S)
_JINJA = re.compile(r"{{.*?}}|{%.*?%}|{#.*?#}", re.S)
# Why: code samples (commands to paste) are not translated.
_HIDDEN = re.compile(
    r"<script\b.*?</script\b[^>]*>|<style\b.*?</style\b[^>]*>|<!--.*?--!?>"
    r"|<pre\b.*?</pre\b[^>]*>|<code\b.*?</code\b[^>]*>",
    re.S | re.I,
)
_TEXT_ATTRIBUTES = re.compile(
    r'\b(?:placeholder|title|aria-label|alt|data-confirm|data-label|data-pending-label)="([^"]*)"'
)
_TEXT_NODE = re.compile(r">([^<>]+)<")
# Why: chart labels and titles live in inline scripts, outside the text nodes.
_SCRIPT_TEXT = re.compile(r"""\b(?:label|title|text)\s*:\s*(['"])([A-Z][a-z][^'"]*)\1""")
_SCRIPT = re.compile(r"<script\b.*?</script\b[^>]*>", re.S | re.I)
# Why: an English literal inside an Alpine expression that renders text is shown as is.
_ALPINE_TEXT = re.compile(r"""\b(?:x-text|x-html|:aria-label|:title|:placeholder)=(["'])(.*?)\1""", re.S)
# Why: a quoted Jinja literal that reads like a sentence or a label is shown as is.
_JINJA_LITERAL = re.compile(r"""(?<![\w(])(?<!== )(?<!!= )(['"])([A-Z][a-z]+(?: [^'"]*)?|[a-z]+ [a-z][^'"]*)\1""")
_MARKED_CALL = re.compile(r"""\b(?:_|gettext|ngettext)\(\s*(['"]).*?\1""", re.S)


def _untranslated_template_text(source: str) -> list[str]:
    found = []
    tags = [tag for tag in _JINJA.findall(_JINJA_TRANS.sub("", source)) if not tag.startswith("{#")]
    for tag in tags:
        unmarked = _MARKED_CALL.sub("", tag)
        found += [literal for _quote, literal in _JINJA_LITERAL.findall(unmarked)]
    for script in _SCRIPT.findall(source):
        found += [literal for _quote, literal in _SCRIPT_TEXT.findall(script)]
    for _quote, expression in _ALPINE_TEXT.findall(_JINJA.sub("", source)):
        found += [literal for _q, literal in _JINJA_LITERAL.findall(expression)]
    markup = _HIDDEN.sub("", _JINJA.sub("", _JINJA_TRANS.sub("", source)))
    markup = re.sub(r"&\w+;|&#\d+;", " ", markup)
    for text in [*_TEXT_NODE.findall(markup), *_TEXT_ATTRIBUTES.findall(markup)]:
        if WORD.search(SAME_IN_BOTH.sub("", text)):
            found.append(" ".join(text.split()))
    return found


@pytest.mark.parametrize(
    "hidden",
    [
        '<script>var shown = "<b>Hello world</b>";</script >',
        "<SCRIPT>var shown = '<b>Hello world</b>';</SCRIPT\n>",
        "<style>p::after { content: '<b>Hello world</b>'; }</style >",
        "<!-- <b>Hello world</b> --!>",
    ],
)
def test_hidden_markup_ends_at_any_end_tag_the_browser_accepts(hidden):
    assert _untranslated_template_text(f"{hidden}<p>{{{{ _('Saved') }}}}</p>") == []


def test_templates_have_no_untranslated_text():
    offenders = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        if name in BILINGUAL_TEMPLATES:
            continue
        found = _untranslated_template_text(path.read_text(encoding="utf-8"))
        if found:
            offenders[name] = found
    assert offenders == {}


# Why: a literal a person could read starts with a capital, has a space and ends a sentence.
SENTENCE = re.compile(
    r"^(?!(?:SELECT|INSERT|UPDATE|DELETE|WITH|CREATE|ALTER|PRAGMA|WHERE|FROM|AND|OR)\b)[A-Z][^\n]*\s[^\n]*[.!?:]$"
)
MARKERS = {"_", "N_", "ngettext"}
# Why: services/habits.py is left out, since its presets are English starter content.
UI_MODULES = [
    "routers/*.py",
    "validation.py",
    "library_validation.py",
    "csrf.py",
    "services/daily_log.py",
    "services/measurements.py",
    "services/training_log.py",
    "services/goal_data.py",
    "services/freedom_log.py",
    "services/finance.py",
    "services/data_transfer.py",
]
NOT_UI = {"routers/api.py", "routers/__init__.py", "routers/oura_webhook.py"}


def _unmarked_messages(path: Path) -> list[str]:
    """Sentence-like literals outside _()/N_()/ngettext(), docstrings and log calls.

    A line commented `i18n: internal` is a message no person sees (an exception
    caught and logged, an API detail) and is skipped.
    """
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    skipped: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skipped.add(id(first.value))
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else ""
            if name in MARKERS or owner in {"logger", "logging", "log"}:
                skipped.update(id(child) for child in ast.walk(node))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) and id(node) not in skipped:
            skipped.update(id(part) for part in node.values)
            text = "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values).strip()
            if SENTENCE.match(text) and "i18n: internal" not in lines[node.lineno - 1]:
                found.append(f"{path.relative_to(APP).as_posix()}:{node.lineno}: {text[:60]}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped:
            text = node.value.strip()
            if SENTENCE.match(text) and "i18n: internal" not in lines[node.lineno - 1]:
                found.append(f"{path.relative_to(APP).as_posix()}:{node.lineno}: {text[:60]}")
    return found


def test_messages_are_marked():
    offenders = []
    for pattern in UI_MODULES:
        for path in sorted(APP.glob(pattern)):
            name = path.relative_to(APP).as_posix()
            if name not in NOT_UI:
                offenders += _unmarked_messages(path)
    assert offenders == []


def _translated_ids() -> list[str]:
    with catalog_path().open("rb") as handle:
        catalog = read_po(handle)
    return [
        message.id
        for message in catalog
        if isinstance(message.id, str) and len(message.id) >= 12 and message.string and message.string != message.id
    ]


def _leftover_english(text: str) -> list[str]:
    """Translated English ids still on the page, as whole phrases: "Virgil - Admin"
    inside "Virgil - Administracja" is the translation, not a leftover."""
    return [message for message in _translated_ids() if re.search(rf"(?<!\w){re.escape(message)}(?!\w)", text)]


def _visible_text(html: str) -> str:
    html = re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", html, flags=re.S | re.I)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _html_pages() -> list[str]:
    from fastapi.responses import HTMLResponse

    routes = []
    for route in app.routes:
        # Why: included routers are wrapped; their own routes carry the full paths.
        routes += getattr(getattr(route, "original_router", None), "routes", [route])
    paths = sorted(
        {
            route.path
            for route in routes
            if "GET" in (getattr(route, "methods", None) or set())
            and getattr(route, "response_class", None) is HTMLResponse
            and "{" not in route.path
        }
    )
    tabs = ["general", "configuration", "integrations", "data", "automation", "security"]
    steps = [f"/onboarding?step={step}" for step in range(2, 7)]
    return [path for path in paths if path != "/settings"] + [f"/settings?tab={tab}" for tab in tabs] + steps


def _set_language(language: str) -> None:
    central = sqlite3.connect(TMP / "central.db")
    central.execute("UPDATE users SET language = ? WHERE email = ?", (language, TEST_EMAIL))
    central.commit()
    central.close()


@pytest.fixture
def polish(auth_client):
    """A Polish account in a browser that signed in as it (sign-in sets the cookie,
    which is what public pages such as /signup go by)."""
    from app.i18n import LANGUAGE_COOKIE

    _set_language("pl")
    auth_client.cookies.set(LANGUAGE_COOKIE, "pl")
    try:
        yield auth_client
    finally:
        _set_language("en")
        auth_client.cookies.delete(LANGUAGE_COOKIE)


@pytest.fixture
def modules_on():
    """Freedom and Finance are behind module switches; render them too."""
    from tests.helpers import user_db_path

    conn = sqlite3.connect(user_db_path())
    before = dict(
        conn.execute("SELECT key, value FROM app_settings WHERE key IN ('feature_freedom', 'feature_finance')")
    )
    conn.executemany(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')", [("feature_freedom",), ("feature_finance",)]
    )
    conn.commit()
    try:
        yield
    finally:
        conn.execute("DELETE FROM app_settings WHERE key IN ('feature_freedom', 'feature_finance')")
        conn.executemany("INSERT INTO app_settings (key, value) VALUES (?, ?)", list(before.items()))
        conn.commit()
        conn.close()


@pytest.mark.parametrize("path", _html_pages())
def test_polish_pages_render(polish, modules_on, path):
    response = polish.get(path, follow_redirects=False)
    if response.status_code in (302, 303, 307):
        pytest.skip(f"{path} redirects a signed-in account ({response.headers['location']})")
    assert response.status_code == 200
    # Why: the service worker caches one offline page for everyone, so it carries both languages.
    if path != "/offline":
        assert '<html lang="pl"' in response.text or "<html" not in response.text
    text = _visible_text(response.text)
    # Why: the account's goal areas are its data (English starter content), even when one shares a translated word.
    from tests.helpers import user_db_path

    conn = sqlite3.connect(user_db_path())
    for (area,) in conn.execute("SELECT name FROM goal_areas"):
        text = text.replace(area, " ")
    conn.close()
    assert _leftover_english(text) == []


def test_htmx_partial_is_polish(polish):
    from tests.helpers import csrf_token

    token = csrf_token(polish, "/daily")
    response = polish.post(
        "/daily/measurements",
        data={"date": "2026-07-05", "weight": "70", "_csrf_token": token},
        headers={"HX-Request": "true"},
    )
    from urllib.parse import unquote

    assert unquote(response.headers["x-feedback-message"]) == "Zapisano pomiary"


def test_api_errors_stay_english(polish):
    from app.central_db import create_api_token

    central = sqlite3.connect(TMP / "central.db")
    user_id = central.execute("SELECT id FROM users WHERE email = ?", (TEST_EMAIL,)).fetchone()[0]
    central.close()
    import asyncio

    secret = asyncio.run(create_api_token(user_id, "i18n", ["read", "write"], 1))
    try:
        # Why: a Polish account and cookie, through an error with a Polish translation, still get an English API answer.
        response = polish.post(
            "/api/library",
            headers={"Authorization": f"Bearer {secret}"},
            json={"name": " ", "section": "Core"},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "name is required"
    finally:
        central = sqlite3.connect(TMP / "central.db")
        central.execute("DELETE FROM api_tokens WHERE name = 'i18n'")
        central.commit()
        central.close()


def test_feedback_header_carries_polish_safely():
    from urllib.parse import unquote

    from app.feedback import feedback_headers

    headers = feedback_headers("Zapisano zmiany: łódź, żółć", kind="success")
    headers["X-Feedback-Message"].encode("latin-1")
    assert unquote(headers["X-Feedback-Message"]) == "Zapisano zmiany: łódź, żółć"
    assert headers["X-Feedback-Kind"] == "success"


def test_js_catalog_is_embedded_safely(polish, monkeypatch):
    import json

    import app.i18n as i18n

    monkeypatch.setattr(i18n, "_POLISH_JS", {"Saved": "</script><b>Zapisano</b>"})
    page = polish.get("/daily").text
    block = re.search(r'<script type="application/json" id="i18n-catalog"[^>]*>(.*?)</script>', page, re.S)
    assert block, "the page carries the catalog for our scripts"
    assert json.loads(block.group(1)) == {"Saved": "</script><b>Zapisano</b>"}


@pytest.mark.parametrize("path", ["/login", "/signup", "/mfa/verify", "/reset?token=unknown"])
def test_polish_sign_in_pages_render(client, path):
    """The pages before sign-in, as a browser that chose Polish sees them."""
    from fastapi.testclient import TestClient

    from app.i18n import LANGUAGE_COOKIE

    browser = TestClient(app)
    browser.cookies.set(LANGUAGE_COOKIE, "pl")
    response = browser.get(path)
    assert response.status_code in (200, 429)
    assert '<html lang="pl"' in response.text
    assert _leftover_english(_visible_text(response.text)) == []


def test_service_errors_follow_the_page_but_the_api_stays_english(polish):
    from urllib.parse import parse_qs, urlsplit

    from app.i18n import reset_language, set_language
    from app.services.measurements import MeasurementError
    from tests.helpers import csrf_token

    token = csrf_token(polish, "/daily")
    response = polish.post(
        "/daily/measurements",
        data={"date": "2026-07-06", "weight": "999", "_csrf_token": token},
        follow_redirects=False,
    )
    error = parse_qs(urlsplit(response.headers["location"]).query)["err"][0]
    assert error == "Waga musi mieścić się między 20 a 400."

    token = set_language("pl")
    try:
        exc = MeasurementError("{field} must be between {low} and {high}", field="weight", low=20, high=400)
        assert str(exc) == "weight must be between 20 and 400", "str() is the API's English, in any language"
    finally:
        reset_language(token)


def test_no_module_shadows_the_translation_function():
    """`x, _ = pair` in a module that imports _ turns the next _("...") into a call
    on whatever was unpacked; ruff only sees the use-before-assignment half."""
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports_gettext = any(
            isinstance(node, ast.ImportFrom) and node.module == "app.i18n" and any(a.name == "_" for a in node.names)
            for node in tree.body
        )
        if not imports_gettext:
            continue
        comprehension_targets = {
            id(name) for node in ast.walk(tree) if isinstance(node, ast.comprehension) for name in ast.walk(node.target)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and node.id == "_"
                and isinstance(node.ctx, ast.Store)
                and id(node) not in comprehension_targets
            ):
                offenders.append(f"{path.relative_to(APP)}:{node.lineno}")
    assert offenders == []


def test_no_template_shadows_the_translation_function():
    pattern = re.compile(r"{%-?\s*(?:set\s+_\s*=|for\s+_\s+in\b|for\s+_\s*,)")
    offenders = [
        f"{path.relative_to(TEMPLATES)}:{source[: match.start()].count(chr(10)) + 1}"
        for path in sorted(TEMPLATES.rglob("*.html"))
        for source in [path.read_text(encoding="utf-8")]
        for match in pattern.finditer(source)
    ]
    assert offenders == []


_GETTEXT_LITERAL = re.compile(r"""\b(?:_|gettext|ngettext)\(\s*(?:"([^"]*)"|'([^']*)')""")


def test_template_gettext_strings_escape_a_literal_percent():
    """Jinja's newstyle gettext always applies %-formatting, so "100% presence"
    raised on render ("% p" is not a conversion). A literal percent is %%."""
    bare = []
    for path in sorted(TEMPLATES.rglob("*.html")):
        for match in _GETTEXT_LITERAL.finditer(path.read_text(encoding="utf-8")):
            text = match.group(1) if match.group(1) is not None else match.group(2)
            if re.search(r"%(?!%|\()", text.replace("%%", "")):
                bare.append(f"{path.name}: {text}")
    assert bare == []


def test_every_template_compiles():
    """A template Jinja cannot parse is skipped by extraction without an error,
    so its strings would silently drop out of the catalog."""
    from app.main import templates

    for path in sorted(TEMPLATES.rglob("*.html")):
        templates.env.get_template(path.relative_to(TEMPLATES).as_posix())


def test_nothing_is_translated_at_import_time():
    """_() outside a function runs once, at import, in English. Constants use N_()
    and are translated with _() where they are shown."""
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inside = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                inside.update(id(child) for child in ast.walk(node))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", None) in {"_", "ngettext"}
                and id(node) not in inside
            ):
                offenders.append(f"{path.relative_to(APP)}:{node.lineno}")
    assert offenders == []


FEEDBACK_SINKS = {"success_redirect": 2, "error_redirect": 2, "feedback_headers": 0}


def _localized_error_names() -> set[str]:
    import app.main  # noqa: F401 - imports every module that defines one
    from app.i18n import LocalizedError

    found, todo = set(), [LocalizedError]
    while todo:
        for sub in todo.pop().__subclasses__():
            found.add(sub.__name__)
            todo.append(sub)
    return found


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.JoinedStr) or isinstance(node, ast.Constant) and isinstance(node.value, str)


def test_feedback_and_localized_errors_never_take_raw_text():
    """Whatever its shape (no capital, no final stop, a leading placeholder), text
    handed straight to feedback or to a LocalizedError skips translation."""
    errors = _localized_error_names() | {"LocalizedError", "LocalizedLookupError"}
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        name = path.relative_to(APP).as_posix()
        if name in NOT_UI:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            func = node.func.id
            candidates = []
            if func in FEEDBACK_SINKS and len(node.args) > FEEDBACK_SINKS[func]:
                candidates.append(node.args[FEEDBACK_SINKS[func]])
            if func in {"feedback_url", "feedback_redirect"}:
                candidates += [k.value for k in node.keywords if k.arg in {"msg", "err"}]
            if func in errors and node.args:
                first = node.args[0]
                status_first = isinstance(first, ast.Constant) and isinstance(first.value, int)
                candidates.append(node.args[1] if status_first and len(node.args) > 1 else first)
            offenders += [f"{name}:{node.lineno}" for value in candidates if _is_text(value)]
    assert offenders == [], "\n".join(offenders)
