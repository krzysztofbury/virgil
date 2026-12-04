import ipaddress
import logging
import os
from pathlib import Path

# Why: local development reads .env; in Docker, env_file sets the environment.
_env_path = Path(__file__).parent.parent / ".env"
if _env_path.exists():
    with open(_env_path) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _key, _, _val = _line.partition("=")
                os.environ.setdefault(_key.strip(), _val.strip())

ENV = os.environ.get("VIRGIL_ENV", "local")
IS_PROD = ENV == "prod"

ENCRYPTION_KEY = os.environ.get("VIRGIL_ENCRYPTION_KEY", "")
BASE_URL = os.environ.get("VIRGIL_BASE_URL", "http://localhost:8123")
HOST = os.environ.get("VIRGIL_HOST", "0.0.0.0")
PORT = 8123

# Why: the internal LLM serves onboarding and system features, and is the fallback when no user provider is active.
INTERNAL_LLM_MODEL = os.environ.get("VIRGIL_INTERNAL_LLM_MODEL", "gemini/gemini-3-flash-preview")
INTERNAL_LLM_KEY = os.environ.get("VIRGIL_INTERNAL_LLM_KEY", "")

# Why: a user job waiting for the next tick reads as broken, so enqueueing wakes a worker pass; tests turn it off to stay deterministic.
WORKER_WAKE = os.environ.get("VIRGIL_WORKER_WAKE", "true").lower() == "true"

CENTRAL_DB_PATH = os.environ.get(
    "VIRGIL_CENTRAL_DB_PATH",
    str(Path(__file__).parent.parent / "data" / "virgil-central.db"),
)
USERS_DB_DIR = str(Path(CENTRAL_DB_PATH).parent / "users")
# Why: backups belong on another mount, so losing the data volume does not take the copies; empty keeps them in <data>/backups.
BACKUP_DIR_SETTING = os.environ.get("VIRGIL_BACKUP_DIR", "")
# Why: a start that leaves a database unmigrated turns /healthz red and nothing else tells anyone; empty sends nothing.
ALERT_WEBHOOK_URL = os.environ.get("VIRGIL_ALERT_WEBHOOK_URL", "")
# Why: off-site copies (app/services/offsite.py) go to an S3-compatible bucket, encrypted to an age key; a partial set is reported.
OFFSITE_ENDPOINT = os.environ.get("VIRGIL_OFFSITE_ENDPOINT", "").strip()
OFFSITE_BUCKET = os.environ.get("VIRGIL_OFFSITE_BUCKET", "").strip()
OFFSITE_ACCESS_KEY_ID = os.environ.get("VIRGIL_OFFSITE_ACCESS_KEY_ID", "").strip()
OFFSITE_SECRET_ACCESS_KEY = os.environ.get("VIRGIL_OFFSITE_SECRET_ACCESS_KEY", "").strip()
OFFSITE_RECIPIENT = os.environ.get("VIRGIL_OFFSITE_RECIPIENT", "").strip()
ADMIN_EMAILS = [e.strip().lower() for e in os.environ.get("VIRGIL_ADMIN_EMAILS", "").split(",") if e.strip()]
# Why: the documented deployment faces the internet, so open registration would burn disk and LLM; the first account is always allowed.
REGISTRATION_OPEN = os.environ.get("VIRGIL_REGISTRATION_OPEN", "false").lower() == "true"

# Why: a hosted instance requires an authenticator for password accounts (#168); emailed-link accounts are not affected.
REQUIRE_TOTP = os.environ.get("VIRGIL_REQUIRE_TOTP", "false").lower() == "true"

# Why: the landing page (#168) is opt-in, else "/" is sign-in; CONTACT_EMAIL is where "Request access" and invite-only sign-up send people.
LANDING_PAGE = os.environ.get("VIRGIL_LANDING_PAGE", "false").lower() == "true"
CONTACT_EMAIL = os.environ.get("VIRGIL_CONTACT_EMAIL", "").strip()
# Why: Plausible runs on the public pages only (landing, privacy, terms); empty loads nothing.
PLAUSIBLE_SCRIPT_URL = os.environ.get("VIRGIL_PLAUSIBLE_SCRIPT_URL", "").strip()
# Why: the operator is named as data controller on the privacy policy and provider on the terms; empty leaves them out.
OPERATOR_NAME = os.environ.get("VIRGIL_OPERATOR_NAME", "").strip()
OPERATOR_ADDRESS = os.environ.get("VIRGIL_OPERATOR_ADDRESS", "").strip()
OPERATOR_TAX_ID = os.environ.get("VIRGIL_OPERATOR_TAX_ID", "").strip()

# Why: mail (#168): "" sends nothing, "log" logs each message for development, "smtp" sends; sign-in links need mail.
MAIL_BACKEND = os.environ.get("VIRGIL_MAIL_BACKEND", "").strip().lower()
SMTP_HOST = os.environ.get("VIRGIL_SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("VIRGIL_SMTP_PORT", "587") or 587)
SMTP_USERNAME = os.environ.get("VIRGIL_SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("VIRGIL_SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("VIRGIL_MAIL_FROM", "").strip()
MAIL_REPLY_TO = os.environ.get("VIRGIL_MAIL_REPLY_TO", "").strip()

# Why: Cloudflare's client-IP header is trusted only when the tunnel is the sole ingress; direct deployments keep the peer IP.
TRUST_CLOUDFLARE_HEADERS = os.environ.get("VIRGIL_TRUST_CLOUDFLARE_HEADERS", "false").lower() == "true"


def parse_trusted_proxies(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Addresses or CIDR ranges of the proxies allowed to send CF-Connecting-IP.

    A range covers a Docker network, where the tunnel container gets a new
    address on every recreate. An entry that is not an address or range is
    skipped with a warning: it can only ever trust less, never more.
    """
    networks = []
    for entry in (part.strip() for part in raw.split(",")):
        if not entry:
            continue
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            logging.getLogger(__name__).warning("VIRGIL_TRUSTED_PROXY_IPS: ignoring %r, not an IP or CIDR", entry)
            continue
        if network.prefixlen == 0:
            # Why: every peer could then claim any client address.
            logging.getLogger(__name__).warning("VIRGIL_TRUSTED_PROXY_IPS: ignoring %r, it trusts everyone", entry)
            continue
        networks.append(network)
    return tuple(networks)


TRUSTED_PROXY_IPS = parse_trusted_proxies(os.environ.get("VIRGIL_TRUSTED_PROXY_IPS", ""))

API_KEY = os.environ.get("VIRGIL_API_KEY", "")
API_USER_EMAIL = os.environ.get("VIRGIL_API_USER_EMAIL", "").strip().lower()
# Why: /api/freedom returns intimate journal and relapse content, so a leaked API key does not expose it unless opted in.
API_SENSITIVE = os.environ.get("VIRGIL_API_SENSITIVE", "false").lower() == "true"
# Why: finances over MCP must not also expose Freedom, so balances and the cushion are a separate opt-in.
API_FINANCE = os.environ.get("VIRGIL_API_FINANCE", "false").lower() == "true"
