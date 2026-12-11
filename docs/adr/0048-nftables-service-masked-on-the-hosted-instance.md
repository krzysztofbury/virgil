# 0048: nftables.service is masked on the hosted instance

## Context

The hosted instance runs UFW and Docker, and both write their rules through
`iptables-nft`. The host also had `nftables.service` enabled. That unit loads
`/etc/nftables.conf`, whose stock Ubuntu content starts with `flush ruleset`
and then defines an empty, accept-all `inet filter` table; its stop command is
`nft flush ruleset` as well. Starting, restarting or stopping it therefore
empties the whole kernel ruleset, the tables UFW and Docker wrote included.

The `nftables` package's maintainer script runs `deb-systemd-invoke
try-restart nftables.service` on every upgrade. `try-restart` acts on any
active unit, enabled or not, and the unit stays active after boot
(`RemainAfterExit=yes`). On 2026-12-11 a `site.yml` run upgraded `nftables`;
the restart removed Docker's NAT and FORWARD rules, no container could reach
the internet, the tunnel dropped and the site answered 530 until Docker was
restarted (#356). Unattended upgrades would do the same when an `nftables`
update reaches the security pocket.

## Decision

`site.yml` disables and masks `nftables.service` before the package upgrade,
and only when `/etc/nftables.conf` is the stock file (checked by its SHA-256);
any other content stops the run for review, since masking would keep those
rules out of the next boot. The unit is not stopped, because stopping it
flushes the ruleset too.

- A masked unit cannot be started or restarted, so `try-restart` fails and the
  maintainer script ignores the failure. The script's `deb-systemd-helper
  unmask` only lifts a mask that `deb-systemd-helper` itself created; an upgrade
  from `1.0.9-1build1` to `1.0.9-1ubuntu0.2` in an Ubuntu 24.04 container left
  the administrator's mask in place and did not restart the unit.
- Nothing on the host needs the unit: UFW loads its own rules from
  `ufw.service`, Docker writes its rules when the daemon starts, and the stock
  file adds no filtering. The firewall assertions in `site.yml` read
  `ufw status` and `nft list ruleset` directly, so they do not depend on it.

The guard does not cover every path that can flush the ruleset (an operator's
`nft flush ruleset`, another firewall package), so `site.yml` also checks
Docker's rules after the upgrade and at the end, restarts Docker only when they
are gone (`live-restore` keeps the containers running), and ends by proving
outbound network from the app container and a 200 from the public `/healthz`.

## Consequences

- An `nftables` upgrade, by `site.yml` or unattended upgrades, no longer
  touches the running ruleset.
- Anyone who later wants rules in `/etc/nftables.conf` must unmask the unit
  and change the checksum in `site.yml` in the same reviewed change, and must
  restart Docker and reload UFW after any start of the unit.
