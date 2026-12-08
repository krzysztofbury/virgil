#!/usr/bin/env python3
"""Release the hosted instance by image digest over SSH (#174).

    uv run python scripts/deploy.py release [SHA]   # default: the head of remote main
    uv run python scripts/deploy.py env              # render /etc/virgil/*.env from 1Password

A release takes a commit on remote `main` whose CI run succeeded, resolves the
digest CI published as `sha-<SHA>`, installs infra/compose/compose.yaml, pins
that digest in /opt/virgil/release.env, and waits for the container to be
healthy. It then checks that the public site serves that commit. There is no
automatic rollback: migrations are one-way and an older image refuses a newer
database (RELEASE.md). The previous pin stays in release.env.previous.

At the end, a release reads the host once more and prints the evidence the
release record needs (docs/post-deploy-evidence.md): the previous pin and the
commit GHCR published it for, the container's startup line, memory against
mem_limit, host disk and the image each Compose service's running container
was created from. Only values of an expected shape are printed, never an
env value or the host address.

Order on a new host: run `env` before the first `release`, because Compose
requires /etc/virgil/virgil.env. Until the tunnel routes the public name, pass
`--no-public-check`; the release then ends once the container is healthy.
After the container is healthy, a release removes every image no container
uses except the previous pin, so going back to release.env.previous needs no
pull from GHCR.

The host address comes from the materialized, ignored host variables
(infra/ansible/README.md). Nothing here holds a secret.
"""

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "krzysztofbury/virgil"
IMAGE = f"ghcr.io/{REPOSITORY}"
HOST_VARS = ROOT / "infra/ansible/inventory/host_vars/virgil-production.yml"
KNOWN_HOSTS = ROOT / "infra/ansible/known_hosts"
COMPOSE = ROOT / "infra/compose/compose.yaml"
ENV_TEMPLATES = {
    "/etc/virgil/virgil.env": ROOT / "infra/compose/virgil.env.tpl",
    "/etc/virgil/cloudflared.env": ROOT / "infra/compose/cloudflared.env.tpl",
}
BASE_URL = "https://virgil.pl"
_USER_AGENT = f"virgil-deploy (+https://github.com/{REPOSITORY})"
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MANIFEST_TYPES = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)

# Why: images pulled by digest are never dangling, so `docker image prune` would keep them all; images in use and the rollback pin stay.
_IMAGE_CLEANUP = r"""
if keep=$(docker ps --all --quiet | xargs -r docker inspect --format '{{.Image}}'); then
  previous=$(sed -n 's/^VIRGIL_IMAGE=//p' release.env.previous 2>/dev/null || true)
  if [ -n "$previous" ]; then
    keep="$keep $(docker image inspect --format '{{.Id}}' "$previous" 2>/dev/null || true)"
  fi
  for id in $(docker image ls --quiet --no-trunc | sort -u); do
    case " $(echo $keep) " in
      *" $id "*) ;;
      *) docker image rm "$id" >/dev/null 2>&1 || echo "could not remove image $id" >&2 ;;
    esac
  done
else
  echo "image cleanup skipped: the images in use could not be listed" >&2
fi
"""

# Why: the new pin replaces the old one only once the image is on disk, so a failed pull never pins a missing image.
_RELEASE_SCRIPT = (
    r"""
set -eu
image="$1"
revision="$2"
exec 9>/run/virgil-deploy.lock
flock -n 9 || { echo "another release is running" >&2; exit 75; }
cd /opt/virgil
docker pull --quiet "$image" >/dev/null
[ -f release.env ] && cp -p release.env release.env.previous
umask 077
printf 'VIRGIL_IMAGE=%s\nVIRGIL_REVISION=%s\n' "$image" "$revision" > release.env.new
mv release.env.new release.env
docker compose --file compose.yaml --env-file release.env up --detach --remove-orphans --wait --wait-timeout 420
"""
    + _IMAGE_CLEANUP
)


_SERVICE_IMAGES = r"""
for service in $(docker compose --file compose.yaml --env-file release.env config --services 2>/dev/null); do
  id=$(docker compose --file compose.yaml --env-file release.env ps --quiet "$service" 2>/dev/null | head -n 1)
  reference=""
  repo_digests=""
  if [ -n "$id" ]; then
    reference=$(docker inspect --format '{{.Config.Image}}' "$id" 2>/dev/null)
    image_id=$(docker inspect --format '{{.Image}}' "$id" 2>/dev/null)
    [ -n "$image_id" ] && repo_digests=$(docker image inspect --format '{{join .RepoDigests " "}}' "$image_id" 2>/dev/null)
  fi
  printf 'service=%s %s %s\n' "$service" "$reference" "$repo_digests"
done
"""

# Why: release_evidence() prints a value only in its expected shape, so nothing else the host says reaches the output.
_EVIDENCE_SCRIPT = (
    r"""
export LC_ALL=C
cd /opt/virgil || exit 1
[ -f release.env.previous ] && grep -E '^VIRGIL_(IMAGE|REVISION)=' release.env.previous | sed 's/^/previous_/'
printf 'startup=%s\n' "$(docker logs virgil 2>&1 | grep -F 'Virgil version=' | tail -n 1)"
printf 'memory=%s\n' "$(docker stats --no-stream --format '{{.MemUsage}}' virgil)"
df -P -h /var/lib/virgil | awk 'NR == 2 { print "disk=" $3 " of " $2 " (" $5 ")" }'
"""
    + _SERVICE_IMAGES
    + "exit 0\n"
)
_STARTUP = re.compile(
    r"Virgil version=\S+ \u2014 central migration=\w+, user migrations OK for \d+ DB\(s\), \d+ failed"
)
_SIZE = r"\d+(?:\.\d+)?\s?[KMGTP]?i?B?"
_MEMORY = re.compile(rf"{_SIZE} / {_SIZE}")
_DISK = re.compile(rf"{_SIZE} of {_SIZE} \(\d+%\)")
_SERVICE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_REFERENCE = re.compile(r"[a-z][a-z0-9._/-]*(?::\w[\w.-]{0,127})?(?:@sha256:[0-9a-f]{64})?")
_UNAVAILABLE = "unavailable"


class DeployError(RuntimeError):
    pass


def release_env(image: str, revision: str) -> str:
    """What the host's release.env holds for one release."""
    if not image.startswith(f"{IMAGE}@") or _DIGEST.fullmatch(image.split("@", 1)[1]) is None:
        raise DeployError(f"not a pinned {IMAGE} image: {image}")
    if _SHA.fullmatch(revision) is None:
        raise DeployError(f"not a full commit SHA: {revision}")
    return f"VIRGIL_IMAGE={image}\nVIRGIL_REVISION={revision}\n"


def serves_revision(html: str, revision: str) -> bool:
    """The page links its assets with the build's commit as the cache-buster."""
    return f"/static/css/app.css?v={revision}" in html


def release_evidence(host_output: str, image: str, published: Callable[[str], str]) -> list[str]:
    """The release record's host fields from one read of the host.

    `published` maps a commit to the digest GHCR serves as `sha-<commit>`; it
    confirms which commit the previous digest was built from.
    """
    values: dict[str, str] = {}
    for line in host_output.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()

    previous_image = values.get("previous_VIRGIL_IMAGE", "")
    previous_revision = values.get("previous_VIRGIL_REVISION", "")
    if not previous_image and not previous_revision:
        previous = "none (no release.env.previous on the host)"
    elif not previous_image.startswith(f"{IMAGE}@") or _DIGEST.fullmatch(previous_image.split("@", 1)[1]) is None:
        previous = f"{_UNAVAILABLE} (release.env.previous holds no pinned {IMAGE} image)"
    else:
        previous_digest = previous_image.split("@", 1)[1]
        previous = previous_digest
        if _SHA.fullmatch(previous_revision) is None:
            previous += ", its commit is not recorded"
        else:
            try:
                confirmed = published(previous_revision) == previous_digest
            except OSError, DeployError, ValueError, KeyError:
                confirmed = None
            if confirmed:
                previous += f", published as sha-{previous_revision}"
            elif confirmed is None:
                previous += f", recorded for {previous_revision}; GHCR could not be asked to confirm it"
            else:
                previous += f", recorded for {previous_revision}, but GHCR's sha-{previous_revision} is another digest"

    startup = _STARTUP.search(values.get("startup", ""))
    memory = _MEMORY.fullmatch(values.get("memory", ""))
    disk = _DISK.fullmatch(values.get("disk", ""))
    return [
        "Evidence for the release record (docs/post-deploy-evidence.md):",
        f"  Image: {image}",
        f"  Previous pin: {previous}",
        f"  Startup log: {startup.group(0) if startup else _UNAVAILABLE}",
        f"  Memory (used / mem_limit): {memory.group(0) if memory else _UNAVAILABLE}",
        f"  Host disk (used of size): {disk.group(0) if disk else _UNAVAILABLE}",
        *_service_images(host_output),
    ]


def _service_image(fields: list[str]) -> str:
    """A pinned reference as it is; a tag gets the digest the host pulled for that repository."""
    if fields and fields[0].startswith("sha256:"):
        pinned = [digest for digest in fields[1:] if "@" in digest and _REFERENCE.fullmatch(digest)]
        return pinned[0] if pinned else _UNAVAILABLE
    if not fields or _REFERENCE.fullmatch(fields[0]) is None:
        return _UNAVAILABLE
    reference = fields[0]
    if "@" in reference:
        return reference
    repository = reference.rsplit(":", 1)[0] if ":" in reference.rsplit("/", 1)[-1] else reference
    for repo_digest in fields[1:]:
        name, sep, digest = repo_digest.partition("@")
        if sep and name == repository and _DIGEST.fullmatch(digest):
            return f"{reference}@{digest}"
    return f"{reference}, digest {_UNAVAILABLE}"


def _service_images(host_output: str) -> list[str]:
    lines = []
    for line in host_output.splitlines():
        if line.startswith("service="):
            service, *fields = line.removeprefix("service=").split()
            if _SERVICE.fullmatch(service):
                lines.append(f"    {service}: {_service_image(fields)}")
    return ["  Service images:", *lines] if lines else [f"  Service images: {_UNAVAILABLE}"]


def host_target() -> tuple[str, str]:
    if not HOST_VARS.is_file() or not KNOWN_HOSTS.is_file():
        raise DeployError("run scripts/materialize_ansible_host.py first")
    values: dict[str, str] = {}
    for line in HOST_VARS.read_text().splitlines():
        key, sep, value = line.partition(":")
        if sep:
            values[key.strip()] = value.strip().strip('"')
    if values.get("ansible_user") != "root" or not values.get("ansible_port", "").isdigit():
        raise DeployError("materialized host variables are invalid")
    return values["ansible_host"], values["ansible_port"]


def ssh(command: str, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    host, port = host_target()
    argv = [
        "ssh",
        *("-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"),
        *("-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={KNOWN_HOSTS}"),
        *("-o", "GlobalKnownHostsFile=/dev/null", "-o", "HostKeyAlgorithms=ssh-ed25519"),
        *("-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey"),
        *("-i", str(Path.home() / ".ssh/virgil_mikrus_ed25519"), "-p", port, f"root@{host}"),
        command,
        *args,
    ]
    completed = subprocess.run(argv, input=stdin, capture_output=True, timeout=900, check=False)
    if completed.returncode != 0:
        raise DeployError(f"host command failed ({completed.returncode}): {completed.stderr.decode().strip()}")
    return completed


def remote_main_sha() -> str:
    out = subprocess.run(
        ["git", "ls-remote", "origin", "refs/heads/main"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return out.split()[0]


def require_green_main(revision: str) -> None:
    subprocess.run(["git", "fetch", "--quiet", "origin", "main"], cwd=ROOT, check=True)
    on_main = subprocess.run(["git", "merge-base", "--is-ancestor", revision, "origin/main"], cwd=ROOT, check=False)
    if on_main.returncode != 0:
        raise DeployError(f"{revision} is not on remote main")
    runs = json.loads(
        subprocess.run(
            [
                *("gh", "run", "list", "--repo", REPOSITORY, "--workflow", "ci.yml"),
                *("--commit", revision, "--branch", "main", "--event", "push"),
                *("--json", "databaseId,status,conclusion"),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    if not any(run["status"] == "completed" and run["conclusion"] == "success" for run in runs):
        raise DeployError(f"no successful main CI run for {revision}: {runs}")


def published_digest(revision: str) -> str:
    """The digest GHCR serves for the tag CI pushed for this commit (the package is public)."""
    token_url = f"https://ghcr.io/token?scope=repository:{REPOSITORY}:pull"
    with urllib.request.urlopen(token_url, timeout=20) as response:  # nosec B310: fixed https URL
        token = json.load(response)["token"]
    request = urllib.request.Request(
        f"https://ghcr.io/v2/{REPOSITORY}/manifests/sha-{revision}",
        method="HEAD",
        headers={"Authorization": f"Bearer {token}", "Accept": _MANIFEST_TYPES},
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # nosec B310: fixed https URL
        digest = response.headers.get("Docker-Content-Digest", "")
    if _DIGEST.fullmatch(digest) is None:
        raise DeployError(f"GHCR returned no digest for sha-{revision}")
    return digest


def wait_for_public_revision(base_url: str, revision: str, attempts: int = 10) -> None:
    if not base_url.startswith("https://"):
        raise DeployError("the public URL must be https://")
    for attempt in range(attempts):
        try:
            # Why: Cloudflare answers 403 to urllib's default User-Agent.
            request = urllib.request.Request(f"{base_url}/login", headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(request, timeout=20) as response:  # nosec B310: https only
                if serves_revision(response.read().decode(), revision):
                    return
        except OSError:
            pass
        if attempt < attempts - 1:
            time.sleep(6)
    raise DeployError(f"{base_url} does not serve {revision} yet")


def release(revision: str | None, base_url: str, *, public_check: bool = True) -> None:
    revision = revision or remote_main_sha()
    if _SHA.fullmatch(revision) is None:
        raise DeployError("give the full 40-character commit SHA")
    require_green_main(revision)
    image = f"{IMAGE}@{published_digest(revision)}"
    release_env(image, revision)
    print(f"Releasing {revision} as {image}")
    ssh("install -m 0600 -o root -g root /dev/stdin /opt/virgil/compose.yaml", stdin=COMPOSE.read_bytes())
    ssh("sh -s --", image, revision, stdin=_RELEASE_SCRIPT.encode())
    try:
        if not public_check:
            print(f"Released {revision}; the container is healthy. Public check skipped.")
        else:
            wait_for_public_revision(base_url, revision)
            print(f"{base_url} serves {revision}.")
    finally:
        # Why: the pin is live even when the public check fails; its record needs the host fields, and a re-run would call it previous.
        print_release_evidence(image)


def print_release_evidence(image: str) -> None:
    """The release is done by now; a failed read leaves the fields unavailable instead of failing it."""
    try:
        host_output = ssh("sh -s", stdin=_EVIDENCE_SCRIPT.encode()).stdout.decode(errors="replace")
    except DeployError, OSError, subprocess.TimeoutExpired:
        # Why: the error text can carry the host address.
        print("The host read for the evidence failed; its fields below are unavailable.", file=sys.stderr)
        host_output = ""
    for line in release_evidence(host_output, image, published_digest):
        print(line)


def render_env() -> None:
    for destination, template in ENV_TEMPLATES.items():
        rendered = subprocess.run(
            ["op", "inject", "--in-file", str(template)], capture_output=True, check=False, timeout=60
        )
        if rendered.returncode != 0:
            raise DeployError(f"op inject failed for {template.name}")
        ssh(
            f"umask 077 && cat > {destination}.new && mv {destination}.new {destination}",
            stdin=rendered.stdout,
        )
        print(f"Wrote {destination}; it applies on the next release.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    release_parser = commands.add_parser("release", help="release a commit on main by digest")
    release_parser.add_argument("revision", nargs="?", help="full commit SHA; default the head of remote main")
    release_parser.add_argument("--base-url", default=BASE_URL)
    release_parser.add_argument(
        "--no-public-check", action="store_true", help="stop at a healthy container, before the tunnel serves it"
    )
    commands.add_parser("env", help="render the host's env files from 1Password")
    arguments = parser.parse_args()
    try:
        if arguments.command == "release":
            release(arguments.revision, arguments.base_url, public_check=not arguments.no_public_check)
        else:
            render_env()
    except DeployError as error:
        print(f"deploy failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
