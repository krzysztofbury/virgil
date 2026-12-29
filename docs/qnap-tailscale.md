# A private Virgil on a QNAP, over Tailscale only

This runs Virgil on a QNAP NAS (Container Station, x86_64) for the devices on
your own [Tailscale](https://tailscale.com) network, your tailnet, and nobody
else. There is no public address, tunnel, domain or open port. To publish Virgil
on the internet instead, use the
[Cloudflare Tunnel setup](../README.md#qnap-nas-deployment).

```text
phone, laptop (tailnet)
    |  https://virgil.<your tailnet>.ts.net
    v
virgil-tailscale   valid certificate, tailnet only
    |  internal Docker network, nothing routed in or out
    v
virgil             FastAPI + SQLite, /data and /backups on the NAS
```

The files are [infra/qnap/compose.yaml](../infra/qnap/compose.yaml) and
[infra/qnap/tailscale/serve.json](../infra/qnap/tailscale/serve.json).
Container Station's editor neither substitutes `${VAR}` nor reads `.env`, so the
compose file has only literal values: you edit the lines marked `EDIT`. The
`${TS_CERT_DOMAIN}` in `serve.json` stays as it is; the Tailscale container fills
it in, not Compose.

What this setup leaves out, compared with the root `docker-compose.yml`:

- **Watchtower.** You update on purpose, to an image digest you chose
  ([below](#update)).
- **autoheal.** It needs the Docker socket, which is root on the NAS. Docker
  still restarts a Virgil that exits, but one that hangs only turns `unhealthy`
  in Container Station: restart it there.
- **Oura's instant updates.** Oura must reach a public address for them.
  Scheduled and manual sync work.

## 1. Prepare the tailnet

In the [admin console](https://login.tailscale.com/admin):

1. On the DNS page, enable MagicDNS and HTTPS certificates, and note the tailnet
   name (`something.ts.net`). A certificate puts the machine name and the tailnet
   name, `virgil.something.ts.net`, in a public log. The log shows the name, and
   does not make the address reachable.
2. Under Access controls, check who may reach your devices. The default policy
   lets every user of the tailnet reach every device. If you share the tailnet,
   limit the `virgil` machine to yourself.

Do not turn on Funnel for this machine: Funnel is what makes a Tailscale address
public. `serve.json` keeps it off.

## 2. Prepare the NAS

Over SSH, as an administrator. If your Container Station share is not
`/share/Container`, change the path here and in the compose file.

```bash
mkdir -p /share/Container/virgil && cd /share/Container/virgil
mkdir -p backups tailscale/state tailscale/config
```

Copy `serve.json` to `/share/Container/virgil/tailscale/config/serve.json`, and
`compose.yaml` to `/share/Container/virgil/compose.yaml`. Then:

```bash
# Both containers run as uid 1000 and must be able to write here.
chown -R 1000:1000 /share/Container/virgil
chmod 700 tailscale/state
```

`tailscale/state` holds the machine's Tailscale key and its certificate key:
leave it out of shared backups.

Edit `compose.yaml`:

- `VIRGIL_BASE_URL`: `https://virgil.` followed by your tailnet name.
- `VIRGIL_ADMIN_EMAILS` and `TZ`.
- The `/backups` source, if you have another disk or volume. It needs a Linux
  filesystem, not exFAT or FAT, and uid 1000 must be able to write it.
- Any other setting you use, from the
  [configuration table](../README.md#configuration). Mail, off-site copies and
  the AI key can also be set later in Settings > Server.

The file then holds your settings and perhaps secrets, so keep the copy private.

**Moving an existing instance?** Do [Move an existing instance](#move-an-existing-instance)
now; it creates `data`. **Starting fresh?** Create it empty:

```bash
mkdir data && chown 1000:1000 data
```

## 3. Start

Either run `docker compose up -d` in `/share/Container/virgil`, or, in Container
Station, create an application and paste the edited `compose.yaml`. If the editor
rejects the long `type: bind` mounts, use the short form
`- /share/Container/virgil/data:/data` for each (add `:ro` to the `/config` one).
The short form silently creates a missing directory owned by root, which neither
container can write, so check step 2 first.

Then sign the machine in to your tailnet, once:

```bash
docker logs virgil-tailscale 2>&1 | grep -A3 'To authenticate'
```

Open the link in a browser and approve the machine. A link left unopened for 10
minutes is replaced: the container restarts and logs a new one.

In the admin console, open the machine's menu and choose **Disable key expiry**.
Without this the login ends after 180 days by default and Virgil becomes
unreachable until you sign the machine in again.

Check that the machine is named `virgil`, not `virgil-1`, which happens when the
name is already taken. If it is, remove the old machine and rename this one, or
use the real name in `VIRGIL_BASE_URL`.

## 4. Check

From a device on the tailnet, with your own address:

```bash
curl https://virgil.<your tailnet>.ts.net/healthz    # {"status":"ok"}
```

The first request can take some seconds while the certificate is issued.

- Open the address, sign in with password and authenticator (or sign up: the
  first account can always be created).
- With Tailscale switched off on that device, on mobile data and again on the
  home Wi-Fi, the address must not open, and neither must
  `http://<NAS address>:8123`.
- `docker exec virgil-tailscale tailscale --socket=/tmp/tailscaled.sock serve status`
  says `tailnet only`.
- `docker ps` shows no published port (`0.0.0.0:...->`) for either container.
- Restart the NAS, wait a few minutes and open the address again.
- Settings > Data shows the newest backup, and the off-site copy if you use one.
  `/share/Container/virgil/backups` has files dated today.

If the address does not answer, read `docker logs virgil-tailscale`. With HTTPS
certificates still disabled in the admin console, it says the node cannot issue
TLS certificates: enable them, then `docker restart virgil-tailscale`. A 502
means Tailscale works and Virgil does not: read `docker logs virgil`.

If the start fails with `Pool overlaps`, another network on the NAS uses
`172.31.81.0/24`. Pick a free range and change every `172.31.81.` in
`compose.yaml` and in `serve.json`.

## API and MCP clients

Create a token under Settings > AI. The client's device must be on the tailnet;
a hosted AI service that connects from its own servers cannot reach this address.

```bash
curl -H "Authorization: Bearer your-token" https://virgil.<your tailnet>.ts.net/api/summary
claude mcp add --transport http --scope user virgil https://virgil.<your tailnet>.ts.net/mcp \
  --header "Authorization: Bearer your-token"
```

After a move, existing tokens stay valid: change only the address, and drop any
`CF-Access-*` headers.

## Oura

In your app at [cloud.ouraring.com](https://cloud.ouraring.com/oauth/applications)
add the redirect URI `https://virgil.<your tailnet>.ts.net/settings/oura/callback`.
Oura only sends your browser there, so a private address works as long as that
browser is on the tailnet. Leave "Instant updates" off.

## Move an existing instance

The bundle made here contains your data and the encryption key in the clear.
Delete the copies you no longer need once the move is checked.

Never let the old and the new instance run at the same time: both would sync, and
the first to refresh the Oura token can disconnect the other.

**On the old instance**

1. In Settings > Integrations, turn off Oura's "Instant updates", so Oura stops
   calling the old address. If you forget, turn it off on the new instance:
   Virgil keeps the old callback address and removes those subscriptions.
2. Note the running image. The first start on the NAS must use the same version
   or a newer one, since an older image refuses a newer database:
   `docker inspect --format '{{.Config.Image}} {{.Image}}' virgil`
3. Note the settings in its `.env` or compose file. Settings made in Settings >
   Server move with the data.
4. Stop Virgil and whatever could start it again (`watchtower` too), then make a
   bundle. With the root `docker-compose.yml`:

   ```bash
   docker compose stop watchtower virgil
   docker compose run --rm --no-deps virgil /app/.venv/bin/python scripts/recovery.py \
     create --central /data/virgil-central.db --destination /backups/move --stopped
   ```

   This copies every database and the key, and writes their SHA-256 checksums to
   `manifest.json`. The key comes from `VIRGIL_ENCRYPTION_KEY` when the old
   instance sets it, otherwise from `data/virgil.key`. `Recovery refused: ...
   virgil.key` means it found neither: use `docker compose run` as above, which
   passes the variable, not a bare `docker run`.
5. Copy the `move` directory to `/share/Container/virgil/backups/move` on the
   NAS, for example with `rsync -a` over SSH.

**On the NAS**, after step 2 above and before the first start. `IMAGE` is the
value of Virgil's `image:` line in `compose.yaml`:

```bash
cd /share/Container/virgil
IMAGE='ghcr.io/krzysztofbury/virgil:sha-...@sha256:...'
chown -R 1000:1000 backups/move
docker run --rm --network none -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py verify /virgil/backups/move
docker run --rm --network none -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py restore /virgil/backups/move --destination /virgil/data
```

`verify` recomputes the checksums and must print `Recovery verify complete.`
`restore` refuses an existing `data` directory, so it cannot overwrite one. It
puts the key in `data/virgil.key`: leave `VIRGIL_ENCRYPTION_KEY` out of
`compose.yaml`, or set it to exactly that value. If `/backups` points at another
disk, copy the bundle there or adjust the paths.

Continue with [3. Start](#3-start) and [4. Check](#4-check), and also check that:

- your usual password and authenticator work, and recent entries are there;
- the Oura and Garmin cards in Settings > Integrations are still connected and
  "Sync now" succeeds, which shows the stored credentials decrypt;
- API and MCP clients work with the new address;
- the next off-site copy succeeds, if you use them.

**The way back.** The old instance is untouched. Stop the new one first
(`docker stop virgil virgil-tailscale`), then start the old one. What you entered
on the NAS in the meantime stays there. To take it along, make a bundle on the
NAS as in [Update](#update) and restore it on the old host as in the
[recovery guide](recovery.md#verify-and-restore); the old host then needs the same
image version or a newer one. If a sync ran on the NAS, Oura may need to be
connected again.

Keep the old instance stopped for a week or two, then remove its data, its
tunnel and DNS record, and both `move` bundles.

## Update

Nothing updates by itself. Read the [changelog](../CHANGELOG.md), pick a commit
on `main` whose CI run is green, and get its digest:

```bash
cd /share/Container/virgil
docker pull ghcr.io/krzysztofbury/virgil:sha-<full commit>
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/krzysztofbury/virgil:sha-<full commit>
```

Migrations are one-way, so make a bundle first, with a new name each time and
`IMAGE` set to the current `image:` value:

```bash
docker stop virgil
docker run --rm --network none -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py create --central /virgil/data/virgil-central.db \
  --destination /virgil/backups/before-update-2026-12-29 --stopped
```

If `compose.yaml` sets `VIRGIL_ENCRYPTION_KEY`, add `-e VIRGIL_ENCRYPTION_KEY=...`
with that value. Then put the new tag and digest in the `image:` line and run
`docker compose up -d`, or edit the application in Container Station. Check
`/healthz`, and the version in `docker logs virgil | grep version=`.

To go back, stop `virgil`, move `data` aside, restore the bundle to
`/virgil/data` as in the move above, put the old `image:` line back and start.
Anything entered after the update is then only in the directory you moved aside.

Update Tailscale the same way, by its `image:` line; its login is in
`tailscale/state` and survives.
