# Verification

What has actually been run against Virgil, newest first: the command, the
revision, the outcome and what it does not prove. Add an entry after a
production release, a host change, a restore drill or any check whose result
someone will rely on later, and link to where the full record lives (an issue
comment written with [the post-deploy template](docs/post-deploy-evidence.md),
a CI run, a PR). Keep host addresses, tailnet names, account details and
personal data out: this file is public.

Coverage, a test count or green CI alone is not an entry
([AGENTS.md](AGENTS.md#this-is-not-evidence)). Restore drills also go to
[the recovery guide](docs/recovery.md#restore-drill-record) and load checks to
[docs/load-check.md](docs/load-check.md).

## Release of 82a1a32: code scanning fixes, cloudflared 2026.12.0, Actions updates (#369, 2026-12-16)

- **Revision:** [`82a1a32`](https://github.com/krzysztofbury/virgil/commit/82a1a32e2752bf3b2b4a2d39ef89d1c9651ad61c),
  the merge of [#367](https://github.com/krzysztofbury/virgil/pull/367). It
  carries the code scanning fixes for #366 (#367), cloudflared 2026.11.2 to
  2026.12.0 in `infra/compose/compose.yaml`
  ([#360](https://github.com/krzysztofbury/virgil/pull/360)) and the GitHub
  Actions updates ([#359](https://github.com/krzysztofbury/virgil/pull/359)).
  Main [CI run](https://github.com/krzysztofbury/virgil/actions/runs/49837283464) succeeded.
- **Command:** with the owner's approval on #369,
  `uv run python scripts/deploy.py release 82a1a32e2752bf3b2b4a2d39ef89d1c9651ad61c`.
- **Outcome:**
  - The release pinned
    `sha256:a2ab108cd5c016d9ae1da7f7823f09b076d61589ce07adb0bc30dfcc1eee0312`,
    replacing the pin of `40fb649`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=82a1a32e…` with the central migration ok and user
    migrations OK for 1 database, 0 failed. Memory was 283.8 MiB of 640 MiB;
    host disk 27% used.
  - `Service images:` showed `cloudflared` at 2026.12.0 by digest.
  - Full record in the
    [release comment](https://github.com/krzysztofbury/virgil/issues/369#issuecomment-7777104760).
- **Not proved by this record:** a signed-in page, including the `/oura`
  redirect and MFA cookie changes from #367, password and MFA sign-in, and
  load.

## Garmin before launch: what is and is not proved (#333, part of #57, 2026-12-11)

- **Revision:** the branch of the pull request that closes #333, before
  merge; no release and no production run.
- **Proved, by tests only:** `tests/test_garmin_schedule.py` drives the
  scheduler step and the real worker and `garmin_sync` handler against a
  synthetic, library-shaped Garmin with a stepped clock: one sync per clock
  hour, a throttle or an unreachable Garmin backing the account off 2, 4, 8,
  16, then 24 and 24 hours with no job retry in between, a success and a new
  connection ending the backoff, a refused token stopping the schedule for 48
  hours of ticks with no Garmin call until the account connects again, and a
  second account syncing on the hour while the first backs off.
- **Earlier evidence:** one owner-run sign-in and one day read back from the
  hosted server's address on 2026-12-08, with no MFA asked (#57).
- **Not proved before launch:**
  - The MFA step on a real Garmin account that asks for a code.
  - Hourly sync over days and weeks without Garmin throttling or blocking the
    server's address. This is load-sensitive ([docs/load-check.md](docs/load-check.md)):
    a quiet window is not evidence, and no load check has run.
  - Token refresh when Garmin's tokens expire, about six months after
    connecting.
  - That a real Garmin throttle reaches Virgil as the library's
    too-many-requests error, which the backoff keys on; the tests raise it
    from a stand-in.

## Release of 2ff2b37: Garmin (Beta), wearables page and API (#57, 2026-12-11)

- **Revision:** [`2ff2b37`](https://github.com/krzysztofbury/virgil/commit/2ff2b3701c106ea06593003f514a750312fb3ac8),
  the merge of [#353](https://github.com/krzysztofbury/virgil/pull/353). It
  carries the source-neutral wearable tables (#339), the main wearable choice
  (#341), wearable data over REST and MCP (#343), Garmin connect with MFA
  (#338), Garmin sync on connect and Sync now (#344), the privacy policy and
  terms naming Garmin (#345), the wearables page (#342), the review follow-ups
  (#350), the hourly Garmin sync with per-account backoff (#349) and its
  leftovers (#353). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/48823555535) succeeded.
- **Command:** with the owner's approval on #352,
  `uv run python scripts/deploy.py release 2ff2b3701c106ea06593003f514a750312fb3ac8`.
- **Outcome:**
  - The release pinned
    `sha256:74460cc80ac21f4609af3cc9cd27a9fac3649707206d8447a40abcfdc99ea77c`,
    replacing the pin of `562b1e3`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=2ff2b37…` with the central migration ok and user
    migrations OK for 1 database, 0 failed, including migrations 041 and 042.
    Memory was 296.8 MiB of 640 MiB (288 MiB before); host disk 31% used.
  - Full record in the
    [release comment](https://github.com/krzysztofbury/virgil/issues/57#issuecomment-7627130879).
- **Not proved by this record:** a signed-in page or API/MCP call, a real
  Garmin sign-in with MFA, Garmin field names and units on a live account,
  weeks of hourly sync and the backoff against a real Garmin throttle (load),
  and token refresh at expiry.

## Release of 562b1e3: uv 0.13.12, service images in the evidence, CI under xdist (#314, 2026-12-08)

- **Revision:** [`562b1e3`](https://github.com/krzysztofbury/virgil/commit/562b1e3193ab83dc78b45176d6e47729f4c05304),
  the merge of [#318](https://github.com/krzysztofbury/virgil/pull/318). It
  carries the `Service images:` release evidence ([#313](https://github.com/krzysztofbury/virgil/pull/313)),
  uv 0.13.12 as the one pinned version, which moves the image's uv from 0.13.8
  ([#315](https://github.com/krzysztofbury/virgil/pull/315)), and CI under
  pytest-xdist (#318). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/48056426397) succeeded.
- **Command:** with the owner's approval,
  `uv run python scripts/deploy.py release 562b1e3193ab83dc78b45176d6e47729f4c05304`.
- **Outcome:**
  - The release pinned
    `sha256:e1f379ffbe26b9325ae816582a3ba3345f76a16cc24bbcf98a9d7bcc8a8d6f7c`,
    replacing the pin of `2358567`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=562b1e31…` with the central migration ok and no
    failed user migration. Memory was 288 MiB of 640 MiB (284 MiB before).
  - The new `Service images:` block printed both running services, including
    `cloudflared` at 2026.11.2 by digest.
  - Full record in the
    [release comment](https://github.com/krzysztofbury/virgil/issues/314#issuecomment-7516737660).
- **Not proved by this record:** a signed-in page or API call, password and
  MFA sign-in, and load.

## Release of 2358567: filelock 4.3.0 and future-date reads (#307, 2026-12-08)

- **Revision:** [`2358567`](https://github.com/krzysztofbury/virgil/commit/235856741a467575a1f6ffb37519bd4fc7e2d993),
  the merge of [#270](https://github.com/krzysztofbury/virgil/pull/270). It
  carries filelock 4.3.0 ([#309](https://github.com/krzysztofbury/virgil/pull/309)),
  the finance and Blood Work future-date fixes #310 and #311, setup-uv 10.4.0
  (#269) and cloudflared 2026.11.2 (#270). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/47927522237) succeeded.
- **Command:** with the owner's approval,
  `uv run python scripts/deploy.py release 235856741a467575a1f6ffb37519bd4fc7e2d993`.
- **Outcome:**
  - The release pinned
    `sha256:d6818d538cd5cb1995c9b183a9b19b883527da0ac74578245f3732ea4c363435`,
    replacing the pin of `a212de0`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=23585674…` with the central migration ok and no
    failed user migration. Memory was 284 MiB of 640 MiB (298 MiB before).
  - Full record in the
    [release comment](https://github.com/krzysztofbury/virgil/issues/307#issuecomment-7508322273).
- **Not proved by this record:** a signed-in page or API call on the released
  paths, the cloudflared version the host now runs, password and MFA sign-in,
  and load.

## Release of a212de0: Python 3.15.2, future dates, audit follow-ups (#203, 2026-12-04)

- **Revision:** [`a212de0`](https://github.com/krzysztofbury/virgil/commit/a212de085fe6e6ae5d6bb382e603beef68e256f7),
  the merge of [#304](https://github.com/krzysztofbury/virgil/pull/304). It
  carries Python 3.15.2 ([#283](https://github.com/krzysztofbury/virgil/pull/283)),
  pyyaml 6.0.4 ([#300](https://github.com/krzysztofbury/virgil/pull/300)), the
  future-date fixes #271 to #273, the WOD parser fixes #274 and #296, the medical
  import date check #297 and the test and comment audit follow-ups. Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/47352622064) succeeded.
- **Command:** with the owner's approval,
  `uv run python scripts/deploy.py release a212de085fe6e6ae5d6bb382e603beef68e256f7`.
- **Outcome:**
  - The release pinned
    `sha256:e2d5907a61b13295afb721172476bcaa24e48ab64407316bbb101b6f32f6f31b`,
    replacing the pin of `7551d24`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=a212de08…` with the central migration ok and no
    failed user migration. Memory was 298 MiB of 640 MiB (266 MiB before).
  - Full record in the
    [release comment](https://github.com/krzysztofbury/virgil/issues/203#issuecomment-7414348787).
- **Not proved by this record:** a signed-in page or API call on the released
  paths, password and MFA sign-in, and load on the new Python runtime.

## Release of 7551d24: restore column order and Oura sleep range (#254, 2026-11-24)

- **Revision:** [`7551d24`](https://github.com/krzysztofbury/virgil/commit/7551d247f13ef9b26c03939967ccf52744976884),
  the merge of [#254](https://github.com/krzysztofbury/virgil/pull/254). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/45435532350)
  succeeded after its image job was rerun; the first attempt failed exporting
  to the GitHub Actions cache (503 "no healthy upstream").
- **Command:** with the owner's approval,
  `uv run python scripts/deploy.py release 7551d247f13ef9b26c03939967ccf52744976884`.
- **Outcome:**
  - The release pinned
    `sha256:510bbd5beb4a9b0836a69934876764776b235142db74d22c7757aa74d7245051`,
    replacing the pin of `02e1fa5`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=7551d247…` with no failed migration. Memory was 266 MiB of
    640 MiB.
  - Settings > Data > Restore, which had refused an account's own export
    with "The server was updated after this file was checked", applied it. The
    preview changed only the Oura tables, and an export read back afterwards
    matched the restored file's counts.
- **Not proved by this record:** the Oura sleep range change against the live
  API. Its evidence is a comparison of stored days with Oura's data export and
  the PR's tests ([#254](https://github.com/krzysztofbury/virgil/pull/254)).

## Release of 8977d9f: 0.10.0 plus #223, #224, #225 (2026-11-08)

- **Revision:** [`8977d9f`](https://github.com/krzysztofbury/virgil/commit/8977d9f065d28bf5123efa9e4425e6a609dea64f),
  the merge of [#225](https://github.com/krzysztofbury/virgil/pull/225) on top of
  v0.10.0 ([#222](https://github.com/krzysztofbury/virgil/pull/222)),
  [#223](https://github.com/krzysztofbury/virgil/pull/223) (the No Porn reads
  removed) and [#224](https://github.com/krzysztofbury/virgil/pull/224). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/42522160815)
  succeeded.
- **Command:** with the owner's approval,
  `python scripts/deploy.py release 8977d9f065d28bf5123efa9e4425e6a609dea64f`.
- **Outcome:**
  - The release pinned
    `sha256:57c8ac52d0e76d57f40531846f9dcbce92055808b3c879f8ad74829b8275a513`,
    replacing the pin of `1249e69`, and its public check passed.
  - `/livez` 200, `/healthz` 200 `{"status":"ok"}`. The startup log reported
    `Virgil version=8977d9f0…` with no failed migration. Memory was 282 MiB of
    640 MiB.
  - From outside, with a fake key: `/api/noporn` now redirects to `/login`,
    because it is no longer a route. `/api/freedom/porn/history` and
    `/api/summary` answer 401.
- **Full record:** [#218 comment](https://github.com/krzysztofbury/virgil/issues/218#issuecomment-6727035388).
- **Not proved by this record:** an authenticated read without the `feniks`
  key or `get_noporn`, the hover change on a phone, and a WOD parse on
  production. Each is covered by its PR's tests only.

## Release of ef95495 (#181, 2026-10-28)

- **Revision:** [`ef95495`](https://github.com/krzysztofbury/virgil/commit/ef954959cc7ddc409c83f47036e64cdca454b00e),
  the merge of [#181](https://github.com/krzysztofbury/virgil/pull/181)
  (Plausible snippet accepted in Settings > Server, env AI key dropped from
  `infra/compose/virgil.env.tpl`). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/40726524260)
  succeeded.
- **Commands:** with the owner's approval, `uv run python scripts/deploy.py env`
  (rendered both env files from the new template), then
  `uv run python scripts/deploy.py release ef954959cc7ddc409c83f47036e64cdca454b00e`.
- **Outcome:**
  - The release pinned
    `sha256:2f52d92048bacfe7e9ac80d09fbaf13d5462ab9c5acdb68f6999119cf9155c7e`
    and its public check passed (`https://virgil.pl serves ef95495...`).
  - On the host, `/etc/virgil/virgil.env` and the running container's
    environment no longer hold `VIRGIL_INTERNAL_LLM_*`.
  - The container reported healthy.
  - `/privacy` named the AI key saved in Settings > Server ("currently
    OpenAI").
- **Not proved by this record:** that a pasted Plausible snippet was saved on
  production (covered by the PR's tests only), or `/healthz` by itself after the
  release (the container health check uses `/livez`).

## Release of 7114520 with central migration 010 (#180, 2026-10-28)

- **Revision:** [`7114520`](https://github.com/krzysztofbury/virgil/commit/7114520fcc658509081d48200a7405f2f93caa32),
  the merge of [#180](https://github.com/krzysztofbury/virgil/pull/180): server
  settings in the app (#179), legal pages and signup consent, and central
  migration 010 (`server_settings`, `server_llm_providers`,
  `users.terms_accepted_at`). Main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/40718682769)
  succeeded.
- **Before the merge:** migration 010 ran as a dry run on a copy of the
  production registry (`integrity_check` ok, accounts unchanged). The full
  suite (`uv run pytest -q`) passed with 1625 tests. Settings > Server and Users,
  phone width, the signup consent in both languages and the privacy page were
  checked in a browser ([PR description](https://github.com/krzysztofbury/virgil/pull/180)).
- **Command:** with the owner's approval,
  `uv run python scripts/deploy.py release 7114520fcc658509081d48200a7405f2f93caa32`.
- **Outcome:**
  - The release pinned
    `sha256:ce538acac2fc2b4c581c90c8b48f2a2322435bc8915bb3460d023b76fe197dac`
    and its public check passed.
  - The start log shows a central pre-migration snapshot
    (`virgil-central-pre-migration-v009.db`), then "Applying central migration
    010", then "central migration=ok, user migrations OK for 1 DB(s), 0
    failed".
  - The container reported healthy.
  - `/`, `/privacy`, `/terms`, `/login` and `/signup` answered 200.
- **Not proved by this record:** any Settings > Server change on production at
  release time, and the consent checkbox on production (signup there is
  invite-only, so `/signup` shows the waitlist message).

## Cutover follow-up: Oura and MCP clients (2026-10-28)

- **Revision:** not recorded; the
  [comment](https://github.com/krzysztofbury/virgil/issues/174#issuecomment-6475068818)
  was posted after both releases above.
- **Outcome:** `VIRGIL_BASE_URL` is `https://virgil.pl`. After the owner changed
  the Oura redirect URI, scheduled and manual Oura syncs succeeded. The stdio
  wrapper and the hosted `/mcp` endpoint (`initialize`, `tools/list`) answered
  without Cloudflare Access credentials, and the owner's chat bot client works.
- **Not proved:** an MCP tool call on a changed path (only `initialize` and
  `tools/list`), the Oura webhook delivery path.

## Restore drill from the first off-site copy (#174, 2026-10-28)

- **Revision:** the instance at `042d64e`, right after the data move.
- **Command:** the first off-site run uploaded 4 files to R2; the drill
  downloaded that copy, then ran `unseal`, `verify` and `restore`
  ([docs/recovery.md](docs/recovery.md#restore-from-an-off-site-copy)).
- **Outcome:** all three passed, the restored encryption key matches the old
  instance's key, and both restored databases pass `integrity_check`
  ([comment](https://github.com/krzysztofbury/virgil/issues/174#issuecomment-6470995605)).
- **Not proved:** that the restored directory starts and serves pages, password
  and MFA sign-in, and the elapsed time. The
  [2026-10-21 drill](docs/recovery.md#2026-10-21-off-site-copy-restored-on-a-development-machine-47)
  covered startup and page rendering for an earlier bundle. This drill is not
  in the recovery guide's drill record, which needs those fields.

## Data move to the new host (#174, 2026-10-28)

- **Revision:** [`042d64e`](https://github.com/krzysztofbury/virgil/commit/042d64e1b31a528b7628a226f56e96baa437f6d6)
  on the new host.
- **Command:** the old container was stopped and its data directory copied with
  a SHA-256 manifest, checked on the new host; databases were checked with
  `integrity_check` before the move; the encryption key file moved with them.
- **Outcome:** every file matched the manifest. The new instance started with
  every user database migrated and none failed. `virgil.pl` is routed through
  the new tunnel and serves `042d64e`; HTTP redirects to HTTPS, TLS 1.3 is the
  minimum and the app sends HSTS. The public check in `deploy.py` gained a
  User-Agent, because Cloudflare answered 403 to the default one
  ([comment](https://github.com/krzysztofbury/virgil/issues/174#issuecomment-6470995605)).
- **Not proved:** `integrity_check` on the copies after the move (the matching
  checksums stand in for it), or sign-in by each account.

## First release on the new host (#174, 2026-10-28)

- **Revision:** `042d64e`, main
  [CI run](https://github.com/krzysztofbury/virgil/actions/runs/40544757110)
  succeeded; the instance was empty and had no public route yet.
- **Command:** `scripts/deploy.py env`, then
  `scripts/deploy.py release --no-public-check`.
- **Outcome:** both env files written (mode 0600, root). The release by digest
  took about 2 minutes; Compose reported the container healthy, central
  migrations 001 to 009 applied and `/healthz` returned 200. Virgil used 280 MiB
  of its 640 MiB limit, cloudflared 15 of 96, the host 449 of 1024 MiB; disk
  25% used. cloudflared registered four tunnel connections,
  `virgil-heal.timer` is active and nothing listens outside loopback
  ([comment](https://github.com/krzysztofbury/virgil/issues/174#issuecomment-6470180163)).
- **Not proved:** the public route and the script's public check (skipped by
  the flag), behaviour with real data, off-site copies (off until the data
  move).

## Host baseline and tailnet cutover (#174, 2026-10-28)

- **Revision:** `infra/ansible/` and `infra/tailscale/policy.hujson` on the
  [#180](https://github.com/krzysztofbury/virgil/pull/180) branch, before its
  merge.
- **Command:** the provider's break-glass runner was proven first; then
  `site.yml`, a second `site.yml --check` run, and `ssh-tailnet.yml` with
  `ssh_tailnet_stage=join` and then `private`
  ([infra/ansible/README.md](infra/ansible/README.md)).
- **Outcome:** the check-mode rerun changes nothing but the APT index refresh;
  password and keyboard-interactive logins are refused. The host joined the
  tailnet with a tagged one-time key that left no copy on the host or the
  workstation. `sshd` listens on loopback only, UFW is active with no inbound
  rule, and the provider's public SSH port times out from outside. The first
  apply found two baseline fixes: the provider image's default `ufw allow 22`
  rule, and `/run/sshd` missing during validation after a package upgrade
  restarted `ssh.service`
  ([comment](https://github.com/krzysztofbury/virgil/issues/174#issuecomment-6466317465)).
- **Not proved:** the public IPv6 path from outside; the operator's network has
  no IPv6 route. With no listener beyond loopback and no allow rule it is
  closed on the host side only.
