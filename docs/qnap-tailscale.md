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

Over SSH, as root (`sudo -i` from an administrator's account); every command on
the NAS in this guide needs it. If your Container Station share is not
`/share/Container`, change the path here and in the compose file. Always use a
folder of its own, never the one an older Virgil runs from.

```bash
mkdir /share/Container/virgil-tailnet && cd /share/Container/virgil-tailnet
mkdir -p backups tailscale/state tailscale/config
```

Copy `serve.json` to `tailscale/config/serve.json` in that folder, and
`compose.yaml` to `compose.yaml`. Then:

```bash
# Only root may enter the folder, so no other NAS account reaches the data.
chown root:root . compose.yaml
chmod 700 .
chmod 600 compose.yaml
# Both containers run as uid 1000: they write here, and only read the config.
chown 1000:1000 backups tailscale/state
chmod 700 backups tailscale/state
chmod 755 tailscale/config
chmod 644 tailscale/config/serve.json
```

Uid 1000 may already be one of the NAS's own accounts. This prints it, if so:

```bash
awk -F: '$3 == 1000' /etc/passwd
```

That account then owns the data and the Tailscale key, and only the `chmod 700 .`
above keeps it out. Leave that mode in place.

`tailscale/state` holds the machine's Tailscale key and its certificate key:
leave it out of shared backups.

Edit `compose.yaml`:

- `VIRGIL_BASE_URL`: `https://virgil.` followed by your tailnet name.
- `VIRGIL_ADMIN_EMAILS` and `TZ`.
- The `/backups` source, if you have another disk or volume. It needs a Linux
  filesystem, not exFAT or FAT, and uid 1000 must be able to write it. Put it
  inside a folder with the same `root` owner and mode 700 as above.
- Any other setting you use, from the
  [configuration table](../README.md#configuration). Mail, off-site copies and
  the AI key can also be set later in Settings > Server.

The file then holds your settings and perhaps secrets, so keep the copy private.

**Moving an existing instance?** Do [Move an existing instance](#move-an-existing-instance)
now; it creates `data`. **Starting fresh?** Create it empty:

```bash
mkdir data && chown 1000:1000 data && chmod 700 data
```

## 3. Start

Either run `docker compose up -d` in `/share/Container/virgil-tailnet`, or, in
Container Station, create an application named `virgil-tailnet` and paste the
edited `compose.yaml`. If the editor rejects the long `type: bind` mounts, use the
short form `- /share/Container/virgil-tailnet/data:/data` for each (add `:ro` to the `/config` one).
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
- The home network cannot reach Virgil even through a route. If you changed the
  range (`Pool overlaps`, below), use yours in place of `172.31.81.` here. First,
  on the NAS itself, the request must answer, or the failure further down proves
  nothing:

  ```bash
  curl --connect-timeout 5 http://172.31.81.3:8123/livez    # must answer
  ```

  Then on a Linux machine at home, with Tailscale off:

  ```bash
  sudo ip route add 172.31.81.0/24 via <NAS address>
  ip route get 172.31.81.3                                  # must say: via <NAS address>
  curl --connect-timeout 5 http://172.31.81.3:8123/livez    # must fail
  sudo ip route del 172.31.81.0/24
  ```

  On macOS the route commands are `sudo route -n add 172.31.81.0/24 <NAS address>`,
  `route -n get 172.31.81.3` and `sudo route -n delete 172.31.81.0/24`. There the
  second command prints `gateway: <NAS address>` in place of `via`. If the second
  `curl` prints an answer, stop Virgil: this Docker version does not isolate the
  network.
- No other NAS account can read the data. Signed in as an account that is not an
  administrator, try to open `virgil-tailnet` in the Container share over SMB and
  in File Station: both must refuse. If you have no such account, make one for the
  test. `ls -ld /share/Container/virgil-tailnet` as root shows `drwx------` and
  `root`.
- That account cannot swap the folder for one of its own, whose `compose.yaml`
  you would then run as root. As that account, try to rename `virgil-tailnet`,
  over SMB and in File Station: both must refuse. Renaming depends on the share,
  not on the folder's mode (`ls -ld /share/Container/` shows it). If it works,
  rename it back and take away the write access to the Container share of every
  account that is not an administrator.
- If you created the application in Container Station, it may keep its own copy
  of `compose.yaml` outside the folder. `docker compose ls --all` prints the path
  under `CONFIG FILES`. `sudo -u <that account> cat <path>` must say
  `Permission denied`. If it prints the file, keep secrets out of it: set them in
  Settings > Server, and leave `VIRGIL_ENCRYPTION_KEY` out.
- Restart the NAS, wait a few minutes and open the address again.
- Settings > Data shows the newest backup, and the off-site copy if you use one.
  `/share/Container/virgil-tailnet/backups` has files dated today.

If the address does not answer, read `docker logs virgil-tailscale`. With HTTPS
certificates still disabled in the admin console, it says the node cannot issue
TLS certificates: enable them, then `docker restart virgil-tailscale`. A 502
means Tailscale works and Virgil does not: read `docker logs virgil`.

If the start fails with `Pool overlaps`, another network on the NAS uses
`172.31.81.0/24`. Pick a free range and change every `172.31.81.` in
`compose.yaml` and in `serve.json`, and use the new range in the route check above.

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
the first to refresh the Oura token can disconnect the other. `docker stop` is not
enough to keep one down: Docker starts a stopped container with `restart: always`
again when the NAS restarts. `docker compose down` removes the containers and
leaves the data, `.env` and compose files where they are.

The old instance may be on another machine or on this same NAS. On the same NAS
its folder must not be `/share/Container/virgil-tailnet`, and its containers must
be removed (step 5) before the new ones can start, since both use the name
`virgil`.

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
   bundle. With the root `docker-compose.yml`, in the old instance's folder:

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

   If Container Station created the old instance, `docker compose ls --all` prints
   its name and the folder of its compose file. Run the commands of this step and
   the next one there, with `docker compose -p <name>` in place of
   `docker compose`.
5. Remove the old containers, in the same folder:

   ```bash
   docker compose down
   ```

   Do not delete the application in Container Station instead: if its data is in
   the application's own folder, it could go too. Do not start it there either.
6. Copy the `move` directory from the old backup directory to
   `/share/Container/virgil-tailnet/backups/move`. On the same NAS, as root:

   ```bash
   cp -a <old folder>/backups/move /share/Container/virgil-tailnet/backups/move
   ```

   From another machine, an SSH login that is not root cannot write there, so
   copy into a private folder of that login first:

   ```bash
   # On the NAS, as root
   mkdir -m 700 /share/Container/virgil-move &&
     chown <SSH user> /share/Container/virgil-move
   # On the old machine, with sudo if your account may not read the bundle
   rsync -a <old folder>/backups/move <SSH user>@<NAS address>:/share/Container/virgil-move/
   # On the NAS, as root
   cp -a /share/Container/virgil-move/move /share/Container/virgil-tailnet/backups/move &&
     rm -r /share/Container/virgil-move
   ```

   If `mkdir` answers `File exists`, stop and look at the folder
   (`ls -la /share/Container/virgil-move`) before you go on: an earlier attempt
   left it, or another account made it.

**On the NAS**, after step 2 above and before the first start. `IMAGE` is the
value of Virgil's `image:` line in `compose.yaml`:

```bash
cd /share/Container/virgil-tailnet
IMAGE='ghcr.io/krzysztofbury/virgil:sha-...@sha256:...'
docker run --rm --network none --user 0:0 -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py verify /virgil/backups/move
docker run --rm --network none --user 0:0 -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py restore /virgil/backups/move --destination /virgil/data
chown -R 1000:1000 data backups/move
```

These two run as root because only root may create `data` in this folder; the last
line hands the result to Virgil.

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

Keep the old instance down for a week or two, then remove its data, its
tunnel and DNS record, and both `move` bundles.

**The way back.** The old instance's data is untouched. Remove the new containers
first, or they start again with the NAS and sync beside the old ones:

```bash
cd /share/Container/virgil-tailnet && docker compose down
```

If Container Station created the new instance, take its name from
`docker compose ls --all` and run `docker compose -p <name> down`. Then
`docker ps -a` on the NAS must list neither `virgil` nor `virgil-tailscale`. What
you entered in the new instance stays in its folder; to take it along, do
[the steps below](#take-the-new-entries-back) now. Then start the old instance:
`docker compose up -d` in its folder (with `-p <name>` if you used it above). If
"Instant updates" was on before the move, turn it on again there, in Settings >
Integrations. If a sync ran on the new instance, Oura may need to be connected
again.

### Take the new entries back

This puts the new instance's data in place of the old instance's, which is kept
aside. Do it only with both stopped. On the NAS, as root, with `IMAGE` set to the
current `image:` value (if `compose.yaml` sets `VIRGIL_ENCRYPTION_KEY`, pass it as
in [Update](#update)):

```bash
cd /share/Container/virgil-tailnet
docker run --rm --network none -v "$PWD/data:/data" -v "$PWD/backups:/backups" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py create --central /data/virgil-central.db \
  --destination /backups/way-back --stopped
```

Copy `way-back` into the old instance's folder. On the same NAS:

```bash
cp -a backups/way-back <old folder>/way-back
```

To another machine, through a private folder, as in step 6 of the move:

```bash
# On the NAS, as root, still in /share/Container/virgil-tailnet
mkdir -m 700 /share/Container/virgil-move &&
  cp -a backups/way-back /share/Container/virgil-move/ &&
  chown -R <SSH user> /share/Container/virgil-move
# On the old machine
rsync -a <SSH user>@<NAS address>:/share/Container/virgil-move/way-back <old folder>/
# On the NAS, as root
rm -r /share/Container/virgil-move
```

Here too, if `mkdir` answers `File exists`, stop and look at the folder before
you go on, and do not run the other commands.

Then on the machine of the old instance, as root, with `IMAGE` set to the same
value. `data` is its data directory:

```bash
cd <old folder>
mv data data-before-way-back
docker run --rm --network none --user 0:0 -v "$PWD:/virgil" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py restore /virgil/way-back --destination /virgil/data
chown -R 1000:1000 data
```

The old instance needs the same image version or a newer one: with the root
`docker-compose.yml`, run `docker compose pull` there before you start it. Once it
has run well, delete both `way-back` bundles, which hold the key in the clear, and
later `data-before-way-back`.

## Update

Nothing updates by itself. Read the [changelog](../CHANGELOG.md), pick a commit
on `main` whose CI run is green, and get its digest:

```bash
cd /share/Container/virgil-tailnet
docker pull ghcr.io/krzysztofbury/virgil:sha-<full commit>
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/krzysztofbury/virgil:sha-<full commit>
```

Migrations are one-way, so make a bundle first, with a new name each time and
`IMAGE` set to the current `image:` value:

```bash
docker stop virgil
docker run --rm --network none -v "$PWD/data:/data" -v "$PWD/backups:/backups" "$IMAGE" \
  /app/.venv/bin/python scripts/recovery.py create --central /data/virgil-central.db \
  --destination /backups/before-update-2026-12-29 --stopped
```

If `compose.yaml` sets `VIRGIL_ENCRYPTION_KEY`, the bundle needs that value. Read it
into the shell first, so that it stays out of the shell history, and add
`-e VIRGIL_ENCRYPTION_KEY`, without a value, after `--network none`:

```bash
read -rs VIRGIL_ENCRYPTION_KEY && export VIRGIL_ENCRYPTION_KEY   # paste, then Enter
```

Run `unset VIRGIL_ENCRYPTION_KEY` once the bundle is made. Then put the new tag and digest in the `image:` line and run
`docker compose up -d`, or edit the application in Container Station. Check
`/healthz`, and the version in `docker logs virgil | grep version=`.

To go back, stop `virgil`, move `data` aside, restore the bundle to
`/virgil/data` as in the move above (with the bundle's name in place of `move`,
in the `chown` too), put the old `image:` line back and start. Anything entered
after the update is then only in the directory you moved aside.

Every `before-update-*` bundle holds the encryption key in the clear, next to the
data it opens. Once the update has run well for a few days, delete the bundle by
its name, and a `data` directory you moved aside:

```bash
rm -r backups/before-update-2026-12-29
```

Update Tailscale the same way, by its `image:` line; its login is in
`tailscale/state` and survives.
