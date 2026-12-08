"""The image ships the Python and uv that CI tests and a checkout pins.

Dependabot bumps only the Dockerfile (#205), so a patch release would
otherwise ship an interpreter the suite never ran on.
"""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MOVE_UV = (
    "pyproject.toml [tool.uv] required-version is the one uv version: set every "
    "astral-sh/setup-uv version in .github/workflows and the Dockerfile "
    "COPY --from=ghcr.io/astral-sh/uv line (tag and digest) to it."
)


def _match(pattern: str, path: str) -> str:
    found = re.search(pattern, (ROOT / path).read_text(), re.MULTILINE)
    assert found, f"{pattern!r} not found in {path}"
    return found.group(1)


def _required_uv() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    required = pyproject["tool"]["uv"]["required-version"]
    found = re.fullmatch(r"==([\d.]+)", required)
    assert found, f"required-version {required!r} must pin one release as ==X.Y.Z"
    return found.group(1)


def _setup_uv_versions(workflow: Path) -> list[str]:
    text = workflow.read_text()
    versions = []
    for step in re.finditer(r"uses: astral-sh/setup-uv@.*?(?=^\s*- |\Z)", text, re.M | re.S):
        version = re.search(r"^\s+version: (.+)$", step.group(0), re.M)
        assert version, f"a setup-uv step in {workflow.name} has no explicit version"
        value = version.group(1).strip().strip("'\"")
        env = re.fullmatch(r"\$\{\{ env\.(\w+) \}\}", value)
        if env:
            value = _match(rf"^\s+{env.group(1)}: '([\d.]+)'$", f".github/workflows/{workflow.name}")
        versions.append(value)
    return versions


def test_image_python_matches_ci_and_checkout():
    image = _match(r"^FROM python:([\d.]+)-slim@", "Dockerfile")
    ci = _match(r"^  PYTHON_VERSION: '([\d.]+)'$", ".github/workflows/ci.yml")
    checkout = (ROOT / ".python-version").read_text().strip()
    assert image == ci == checkout, (
        "Move every Python pin together: the Dockerfile FROM line, PYTHON_VERSION in "
        ".github/workflows/ci.yml, .python-version, and the version in CONTRIBUTING.md, "
        "README.md and SPEC.md. CI installs Python with uv: if "
        "`uv python install <version>` fails there, move uv as well "
        "(test_uv_pins_match_required_version). "
        "Then run `uv lock --check` and `uv lock --check --script mcp_server/virgil_mcp.py`."
    )


def test_uv_pins_match_required_version():
    required = _required_uv()
    pins = {
        f"{workflow.name} setup-uv": version
        for workflow in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
        for version in _setup_uv_versions(workflow)
    }
    assert pins, "no astral-sh/setup-uv step found in .github/workflows"
    pins["Dockerfile"] = _match(r"^COPY --from=ghcr\.io/astral-sh/uv:([\d.]+)@", "Dockerfile")
    drifted = {where: version for where, version in pins.items() if version != required}
    assert not drifted, f"{drifted} differ from required-version =={required}. {MOVE_UV}"
