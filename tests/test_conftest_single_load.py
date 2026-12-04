"""conftest.py sets up the session's temporary directory and environment when
it loads. Loaded a second time, under another module name, it would make a
fresh empty directory and point the environment at it mid-session (#302)."""

import sys
from pathlib import Path

TESTS = Path(__file__).parent


def _modules_loaded_from(path: Path) -> list[str]:
    return sorted(
        name
        for name, module in list(sys.modules.items())
        if getattr(module, "__file__", None) and Path(module.__file__).resolve() == path.resolve()
    )


def test_conftest_and_helpers_load_under_one_name_each():
    assert _modules_loaded_from(TESTS / "conftest.py") == ["conftest"]
    assert _modules_loaded_from(TESTS / "helpers.py") == ["tests.helpers"]
