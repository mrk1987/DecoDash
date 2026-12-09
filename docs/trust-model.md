# What DecoDash can see — the trust model

DecoDash is a console for hardware you own, running on hardware you own.
This document answers the questions a careful owner asks before plugging
it in: what listens, what is stored, what leaves the house, what it can
change on the Decos, and where the credentials live.

DecoDash has no cloud component or telemetry. Optional features can send
DNS queries, fetch blocklists, initiate DDNS updates, and forward syslog
to configured destinations.

## Listeners

| Port | Service | Scope |
|---|---|---|
| 8766 | dashboard web console | bound to the Pi's LAN IP; only the subnet in `DECO_DASHBOARD_NETWORK` is served |
| 8767 | metrics exporter (optional, off unless installed) | uses its own `DECO_METRICS_BIND`; checks the real TCP peer address against `DECO_METRICS_ALLOW` |
| 53 | DNS suite (optional) | dnsmasq on the Pi's LAN IP; stubby (the encrypted upstream hop) listens on 127.0.0.1 only |
| 514/UDP | log collector (optional) | unauthenticated syslog on the configured dashboard IPv4 address, or a dedicated `DECO_LOG_BIND` address |
| — | control service | Unix socket (`/run/deco-control/control.sock`, `root:deco-monitor-view`, mode 0660) |

The dashboard process runs as a dynamic user with zero Linux
capabilities, `ProtectSystem=strict`, `PrivateTmp`, no home access, and
only `AF_UNIX`/`AF_INET` sockets — it cannot write system paths and cannot
reach the devices' credentials.

Members of `deco-monitor-view` can call the control socket directly,
bypassing dashboard sign-in. Hosts that can reach the UDP listener can
submit messages to the log store. Restrict UDP 514 to your Deco nodes
at your host firewall when the listener is enabled.

## Sign-in

One password, set at install time (min 8 chars) or generated and shown
once. It is stored as a salt + PBKDF2-HMAC-SHA256 digest (600k
iterations) in `/etc/deco-monitor/dashboard-login.json` (0600) — never as
the password itself. Sessions live in memory only: they last eight hours,
end at sign-out, and disappear on every dashboard restart.

**LAN sign-in is plain HTTP.** That is fine on a trusted home LAN and
wrong anywhere else: never port-forward the dashboard, never expose it to
the internet. If you want to reach DecoDash from outside, tunnel it — the
natural fit is the WireGuard server the console itself can run on your
main Deco (Extras > WireGuard Server), or an SSH tunnel to the Pi.

## What the privileged collector reads

Without the optional privileged collector, the console only sees HTTP
reachability (up/down, latency) — nothing else.

With it, a per-node survey runs over an SSH root channel and reads
`wl`, `uci`, `hostapd_cli` state: radios (channel, width, power, country,
noise, utilization, chanim counters), clients (MAC, IP, band, RSSI, PHY
rate), backhaul links, firmware/uptime/load, WireGuard readiness, and
pending config changes. The survey is **read-only**; it writes one JSON
file on the Pi (`privileged.json`), which the dashboard folds into its
snapshot.

The root channel itself: root access on the Deco was discovered and
disclosed by CPlusPlus17 (see [CREDITS.md](CREDITS.md)); DecoDash only
builds on it. One-time key installation (`deco_root_all.py`) proves root
with your TP-Link ID password, appends your SSH public key while
**preserving the vendor key**, backs up the original file, and verifies —
and it can roll that back (`--rollback`). A Deco reboot wipes `/etc` (it
is RAM), so the `deco-root-key` timer re-installs the key; that is also
why the TP-Link ID password is kept on the box.

## What the control service can change

The console's writes go through a separate root service on a Unix socket.
The web process never holds the device credentials — it forwards an
authenticated request and returns the result. Actions are allowlisted,
validated (no shell metacharacters reach the device), serialized, and
require `confirm: true` from the UI. Families:

- **Node:** reboot.
- **Clients:** block/unblock by MAC (runtime, clears on reboot).
- **Radio:** trial (apply → verify → hold → restore), apply & keep,
  country, beyond-the-app knobs (isolation, OFDMA, TxBF, DBDC, beacon),
  SSID toggle. The vendor resyncs its own config on reboot/resync —
  expect those to revert there.
- **LED:** sysfs brightness.
- **VPN servers:** WireGuard (runtime; the persistence recipe rides the
  firmware recipe) and OpenVPN (vendor cert pipeline + firewall rule).
- **Gateway services:** firewall rules, port forwarding, UPnP, DDNS,
  DHCP reservations, QoS readout.
- **Schedules:** reboot schedule, Wi-Fi off-window.
- **Pi-side:** the DNS suite's list/upstream management and the log feed.

Every write path is badged Experimental in the UI until you have proven
it on your hardware. UPnP serving, DHCP leases, and QoS shaping depend
on the gateway role. OpenVPN start has a vendor role gate (Router +
main-AP). The WireGuard start handler configures IPv4 forwarding and
NAT without that gate.

## Where credentials live

| File | Contents | Mode |
|---|---|---|
| `/etc/deco-privileged/deco_root_key` | SSH private key for the root channel | 0600 |
| `/etc/deco-privileged/deco.env` | `DECO_EMAIL` / `DECO_PASSWORD` (TP-Link ID) | 0600 |
| `/etc/deco-privileged/known_hosts.json` | pinned Deco host keys | 0600 |
| `/etc/deco-monitor/dashboard-login.json` | dashboard password digest | 0600 |

Keep these files under `/etc` and out of version control. The repo's
`.gitignore` covers `*.env`, `*.key`, `*.pem`, `deco_root_key`, and
`known_hosts.json` at any depth. It also covers the root-level
`dashboard-login.json` and contents of `/.secrets/` except `.gitkeep`.
Back up the credentials securely. Losing `deco.env` means
re-proving root with the TP-Link ID password.

## What is stored on the Pi

- reachability snapshots + history database (samples, outage windows)
- Coverage planner placements and floor plans (your files)
- per-node log rings (`/var/lib/deco-log`, capped and pruned)
- DNS query log (`/var/log/deco-dnsmasq.log`) and blocklists
- the privileged snapshot (`privileged.json`) — which includes client
  MACs/IPs and traffic counters (`month_traffic` holds real client usage)

The dashboard can mask client addresses in
the UI. If the Pi is shared or backed up somewhere public, treat it as
sensitive: it is a map of your household's devices.

## What leaves the LAN

Only what you explicitly configure:

1. **DNS queries** to the upstream resolver(s) you chose in the DNS suite
   (DoT by default; the default is Quad9, no-logging — change it in
   Extras > DNS Filter or `/etc/deco-dns/upstream.json`).
2. **Blocklist fetches** to the URLs you add as lists.
3. **DDNS updates** sent by the Deco to the configured provider, including
   the domain and WAN address. The updater uses the configured provider
   credentials.
4. **Remote syslog** sent by a Deco to its configured UDP destination.
   Messages leave the LAN if the destination is outside it. The UDP feed
   is unencrypted.

## The firmware recipe (separate, opt-in)

If you go further and build custom firmware with the
[deco-xe75-firmware-recipe](https://github.com/mrk1987/deco-xe75-firmware-recipe),
the trust model changes in one way: **you sign with your own key**, and
your device trusts only your patched verifier and your signature. No
release key is published, no vendor binaries are redistributed, and the
rollback drill is documented as your safety net. See that repo's
SECURITY.md, and this repo's [SECURITY.md](../SECURITY.md) for reporting
concerns about DecoDash itself.
