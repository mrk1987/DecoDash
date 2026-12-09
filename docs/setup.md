# Setting up DecoDash on a plain Debian box

This guide is for the typical DecoDash host: a Raspberry Pi (or any small
Debian / Raspberry Pi OS machine) on your LAN, next to the Deco mesh it
watches. It covers the installer, the configuration files it writes, the
optional DNS filter suite, the optional log collector, and the optional
control plane — plus updates, uninstall and troubleshooting.

For what the console can see and do on your network, read
[trust-model.md](trust-model.md) first.

## What runs where

DecoDash is deliberately **Pi-heavy**: the console, history, DNS filtering
and log collection all run on your box; the Decos stay thin and stock.
That means the DNS suite works on stock firmware — no flashing required.
(If you do want to modify the firmware itself, that is a separate,
opt-in project: [deco-xe75-firmware-recipe](https://github.com/mrk1987/deco-xe75-firmware-recipe).)

| Piece | Runs on | What it is |
|---|---|---|
| Reachability collector | your box | one-shot timer (30 s): HTTP or ICMP checks against each node, writes one JSON snapshot |
| Dashboard | your box | web console on port 8766, password sign-in |
| DNS filter suite (optional) | your box | dnsmasq (blocklists) + stubby (encrypted upstream), port 53 on the LAN |
| Log collector (optional) | your box | UDP :514 listener receiving the nodes' syslog pushes |
| Privileged collector (optional) | your box | read-only device survey over SSH; live radios/clients/backhaul |
| Control service (optional) | your box | root-owned Unix socket for the console's write actions |
| The Decos | the mesh | untouched stock firmware, unless you choose the recipe |

## Hardware and resources

Python 3.11+ standard library only — no pip packages for the core, no
database server. Measured on a Debian 13 box (2 GiB container):

| Service | Resident memory |
|---|---|
| Dashboard UI | ~17 MB |
| Log collector | ~5 MB |
| dnsmasq + stubby (DNS suite) | ~2.3 MB together |
| Control service (when installed) | ~32 MB |

The whole suite stays under ~60 MB resident; the collector itself is a
short-lived one-shot. On-disk state is small: the log ring is capped (2000
lines per source, 7-day prune) and the history database grows with samples
(roughly a few MB per node per month). A Raspberry Pi 3 (1 GB) is
comfortable; a Pi 4 or 5 has plenty of headroom. Checking five nodes every
30 seconds is trivial for any of them.

Requirements: Debian 12/13 or Raspberry Pi OS (Bookworm-based), systemd,
python3 ≥ 3.11. The DNS suite additionally needs the `dnsmasq` and
`stubby` apt packages; the control plane needs `paramiko`.

## Install

```sh
git clone https://github.com/mrk1987/decodash.git
cd decodash
sudo sh install.sh
```

The installer is idempotent — re-run it after `git pull` to refresh the
code. It:

1. checks python3 and systemd, creates the `deco-monitor-view` group;
2. installs the collector + dashboard units and starts them;
3. asks for your main node's IP (or writes the example inventory), then
   writes `/etc/deco-monitor/nodes.json` and `dashboard.env` (bind
   address + allowed subnet, detected from the default route);
4. asks for a dashboard password (min 8 chars; non-interactive runs
   generate one and show it once) and writes the PBKDF2 credential to
   `/etc/deco-monitor/dashboard-login.json` (0600);
5. offers the DNS filter suite and the log collector (both default yes —
   answer `n` to skip either; both can be added later by re-running).

It never overwrites existing configuration in `/etc/deco-monitor`. At the
end it prints the URL to open — usually `http://<pi-address>:8766` — and
the generated password, if one was generated.

`sudo sh install.sh --uninstall` removes the units and code and keeps your
configuration.

## Configuration files

Everything lives under `/etc/deco-monitor` (console) and `/etc/deco-dns`
(DNS suite):

| File | Purpose |
|---|---|
| `nodes.json` | the inventory: name + address per node, `"check": "http"` or `"icmp"`; 1–16 nodes |
| `mesh.json` (optional) | parent/model/firmware per node for the topology map — copy from `examples/mesh.json` |
| `dashboard.env` | `DECO_DASHBOARD_BIND` (LAN IP to serve on), `DECO_DASHBOARD_NETWORK` (subnet allowed to reach it), `DECO_DASHBOARD_NAME` |
| `dashboard-login.json` | the password credential (salt + PBKDF2 digest, 600k iterations); changing it needs a dashboard restart |
| `floors/` (optional) | Coverage planner floor plans — see the README |

After editing `nodes.json` or `mesh.json`, the next collector poll (≤ 30 s)
picks it up; invalid inventory keeps the reachability results and shows an
error on the map.

## DNS filter suite (Extras > DNS Filter)

The installer sets up dnsmasq (port 53 on the Pi's LAN IP, starter
blocklist) in front of stubby (encrypted upstream, DoT to Quad9 by
default). To use it, point your network's DNS at the Pi:

- **Deco as your gateway:** Deco app → Wi-Fi/network settings → DNS, or
  the DHCP DNS fields — set them to the Pi's IP.
- **Another router is your gateway:** set that router's DHCP DNS to the
  Pi's IP.
- **Per-device:** set the DNS server manually on the devices you want
  filtered.

Two honest caveats (also shown in the panel):

- **Dependency:** if the Pi is off, clients using it lose name resolution.
  Advertising a public resolver as backup DNS is an intentional bypass
  of filtering. Clients may use it even while the Pi is up.
- **Placement:** on a Deco mesh in AP/bridge mode the Deco itself does
  not serve DNS — the DNS suite is a gateway-role feature of your *box*,
  which is exactly why it lives there.

One more note for filtered networks: if your firewall or ISP equipment
blocks plain DNS egress from this box (outbound UDP/TCP :53 — a common
home-firewall setting), keep the upstream in **DoT mode** (the default):
it rides :853, which usually passes. The plain-upstream option in the
panel needs a network that allows plain :53 egress.

Management (lists, manual domains, upstream choice) is in the panel. The
underlying files are plain text: `/etc/deco-dns/blocklist.conf`
(`address=/domain/#` lines), `/etc/deco-dns/lists/` (fetched lists),
`/etc/deco-dns/upstream.json` (one or two upstream resolvers, DoT or
plain). Query logging goes to `/var/log/deco-dnsmasq.log` and feeds the
panel's recently-blocked view.

DHCP DNS settings distribute a server address. Clients query port 53,
so keep the suite on port 53 for DHCP clients. If that port is occupied,
free it on the Pi's LAN address or use a separate address.

## Log collector (History > Log)

The collector listens on UDP port 514 at the configured dashboard IPv4
address. Installations without a configured bind address use loopback.
Set `DECO_LOG_BIND` or `DECO_LOG_PORT` in
`/etc/deco-monitor/dashboard.env` to override the address or port, then
restart `deco-log-collector.service`. The nodes push
to it with stock firmware — no flashing:

```sh
# on the Deco node, via its management interface (owner-authorized):
uci set system.system.log_ip='<pi-ip>'
uci set system.system.log_port='514'
uci set system.system.log_proto='udp'
uci commit system
/etc/init.d/log restart
```

The UCI package and section are both named `system`, and the section is
of type `system`. Restarting `log` clears the node's RAM ring. The dashboard
uses the optional control service to configure forwarding and read both
the node's ring (`logread`) and the host-local ring feed. Received lines
land under `/var/lib/deco-log` (2000 lines per source, 7-day prune).

## Control plane (optional, root)

The console's write actions (radio controls, LEDs, WireGuard/OpenVPN
servers, firewall, port forwarding, schedules, VPN, DHCP reservations) go
through a separate root-owned service on a Unix socket. The web process
never holds the device credentials. For a plain-box install, get the
toolset and optional units from the `the source repository` source repo checkout.
The public DecoDash mirror also supplies the toolset in `collector/`,
the rooting guide at `docs/collector.md`, and the units in `deploy/`.
Those files are absent from this checkout.

1. Copy the collector toolset into `/usr/local/lib/deco-privileged/tools`:
   `deco_control.py`, `deco_device.py`, `deco_filepush.py`,
   `deco_privileged.py`, `deco_root.py`, `deco_root_all.py`. In the
   public decodash repo these are mirrored under `collector/`; in the
   reverse-engineering source repo they live in `tools/`.
2. Create `/etc/deco-privileged` (0700) with the credential files
   (0600): `deco_root_key` (SSH private key), `known_hosts.json`,
   `deco.env` (`DECO_EMAIL` / `DECO_PASSWORD` — your TP-Link ID, used to
   prove root once and to self-heal the key after Deco reboots, since a
   reboot wipes `/etc`).
3. Ensure `/etc/deco-dns` (0755) and `/var/lib/deco-privileged` (0700)
   exist. The control unit needs the DNS directory even with DNS filtering
   disabled. The root-key unit needs the state directory for backups.
4. Install the source repo units from `deploy/` — `deco-privileged.service/.timer`,
   `deco-root-key.service/.timer`, `deco-control.service`. Install
   `python3-paramiko` for SSH, run `systemctl daemon-reload`, then enable
   the timers.
5. Run `systemctl start deco-privileged.service deco-control.service`.

The one-time rooting step (installing the SSH key on each node with your
TP-Link ID password, preserving the vendor key, with a rollback) is
documented in the source repo's `docs/root-all-decos.md` and the public
mirror's `docs/collector.md`. Only do this on hardware you own.

For Proxmox containers, `deploy/install_deco_control.py`
automates control-service setup and creates `/etc/deco-dns`. Its companion
`deploy/install_deco_root_key.py` creates `/var/lib/deco-privileged/backups`
and its parent directory.

## Update and uninstall

```sh
cd decodash
git pull
sudo sh install.sh          # refreshes code; config untouched
sudo sh install.sh --uninstall
```

The control plane is not touched by `--uninstall`; remove its units and
`/etc/deco-privileged` yourself when done.

## Troubleshooting

```sh
journalctl -u deco-monitor.service        # collector runs
journalctl -u deco-monitor-ui.service     # dashboard
systemctl list-timers deco-monitor.timer
cat /var/lib/deco-monitor/latest.json     # newest snapshot (root)
```

- **Stale results / down nodes:** check the collector journal, then the
  node's management IP (a Deco reboot changes it with plain DHCP — give
  the nodes static leases or DHCP reservations; the console can manage
  reservations once the control plane is installed).
- **Cannot reach the dashboard from another machine:** the installer
  allows the default-route subnet in `dashboard.env`; widen
  `DECO_DASHBOARD_NETWORK` if your LAN is larger, then
  `systemctl restart deco-monitor-ui.service`.
- **DNS suite not answering:** `systemctl status deco-dnsmasq
  deco-stubby`, then `dig @<pi-ip> doubleclick.net` (should return
  0.0.0.0) and `dig @<pi-ip> example.com` (should resolve via the
  upstream).
- **Log panel empty:** the node must be told to push (section above), and
  UDP :514 must be free on the Pi.

Every write path in the console is confirm-gated and badged Experimental
until proven on your hardware — that is deliberate. See
[trust-model.md](trust-model.md) for the full picture of what the
console touches.