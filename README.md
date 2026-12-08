# DecoDash

DecoDash is a standalone reachability check and mesh console for TP-Link Deco
nodes. The reachability collector runs off-device and checks either the stock
HTTP landing page on port 80 or IPv4 ICMP echo. It uses Python 3.11+ and the
standard library. The collector requires no credentials, opens no listener,
writes no Deco configuration, and has no cockpit dependency. The optional
dashboard runs as a separate local service; a separate allowlisted control
service (see [Controls](#controls)) performs the few writes the console
offers. The systemd unit, group and path names keep the older `deco-monitor`
spelling so the deployed installation does not need a migration.

> **Related:** want to modify the firmware itself instead of watching
> the mesh? That is a separate project:
> **[deco-xe75-firmware-recipe](https://github.com/mrk1987/deco-xe75-firmware-recipe)**
> — a from-scratch recipe (method + tools, no binaries) for building
> your own signed XE75 EU V1 firmware.

![DecoDash console — fleet overview of a healthy four-node mesh](docs/preview.png)

*The console running on synthetic demo data — nodes, clients and SSIDs shown are fictional.*

> **Disclaimer:** DecoDash is an unofficial hobbyist project, provided as-is
> under the [MIT license](LICENSE). Experimental controls can change device
> settings and interrupt network access. Use them on equipment you own or
> administer. Read [SECURITY.md](SECURITY.md) and the
> [trust model](docs/trust-model.md) before enabling privileged access.
> DecoDash is independent of TP-Link.

## What you can use

| Mode | What you get | What it needs |
|---|---|---|
| Stock monitoring | Node reachability and latency, history, recorded topology and coverage planning | A host that can reach the Deco nodes. No device credentials. |
| Live mesh telemetry | Measured backhaul and radio stats, associated clients and extended device state | Optional read-only collector using root SSH on the Deco nodes. |
| Experimental controls | Actions such as reboot, radio settings, VPN and firewall management | Separate control service and root access. Availability depends on the model, firmware and mesh role. |

Privileged features are developed against the XE75 EU on firmware 1.5.1.
See the [trust model](docs/trust-model.md) for access and limitations.

## Run it on a Raspberry Pi

The core stack is Python 3.11+ standard library only — no pip packages,
no database server. Any Raspberry Pi running Debian or Raspberry Pi OS
hosts the reachability checks, history, the coverage planner and the
console for a whole Deco mesh (a Pi 3 is comfortable; 4/5 are plenty).

```sh
git clone https://github.com/mrk1987/decodash.git
cd decodash
sudo sh install.sh
```

The installer sets up the collector timer, the dashboard service and a
login password (it asks for one, or generates it and shows it once),
then prints the URL to open — usually `http://<pi-address>:8766`.
Re-run `sudo sh install.sh` after `git pull` to update; the existing
configuration in `/etc/deco-monitor` is never touched.
`sudo sh install.sh --uninstall` removes it again.

On a fresh interactive install you can opt into the **DNS filter suite** (ad-blocking
resolver + encrypted upstream, managed under Extras > DNS Filter —
point your router's or Deco's DNS at the Pi to use it; up to two
upstream resolvers of your choice) and the **log collector** (a UDP
syslog listener that receives the nodes' log pushes under History >
Log — the stock firmware supports it via UCI, no flashing involved).

Full walkthrough — configuration files, the DNS redirect, the log
collector, the control plane on a plain box, troubleshooting:
[docs/setup.md](docs/setup.md). What the console can see and change on
your network: [docs/trust-model.md](docs/trust-model.md).

The optional extras are documented below: the metrics exporter, the
privileged control plane (radio knobs, LEDs, WireGuard — that part
needs `paramiko` and your Deco credentials), and the manual install
path for hosts that should not run the script.

## Configure and run

Copy `examples/nodes.json` to a local `nodes.json`. Replace the example
addresses with confirmed, stable IPv4 management addresses. Give each node
a unique name. Configure one to sixteen nodes.
Keep the local inventory, credential file and generated snapshots out of
version control. The repository includes example inventories for setup.

- Use `"check": "http"` for the stock management page. A 2xx or 3xx response
  counts as up. The monitor reads headers and leaves redirects unfollowed.
- Use `"check": "icmp"` for standalone ping checks. The host needs its
  platform's `ping` command and permission to send an echo request.
- Set an optional `"source"` to bind to a specific local IPv4 address on a
  host connected to more than one network.

```sh
python3 -Es src/deco_monitor.py nodes.json --require-up
```

The command writes one JSON snapshot to stdout. With `--require-up`, exit
code 2 means a node check failed. Exit code 1 means a configuration or local
I/O error. Without `--require-up`, a successfully collected snapshot can
contain down nodes and still exit 0. Use `--output /path/to/latest.json`
to replace the snapshot atomically.

## Schedule on Debian

The supplied service uses a dynamic user with zero Linux capabilities.
Use HTTP checks for this service. Run these commands as an
administrator from this folder:

```sh
install -d -m 0755 /usr/local/lib/deco-monitor /etc/deco-monitor
install -m 0644 src/deco_monitor.py src/deco_probe.py /usr/local/lib/deco-monitor/
install -m 0644 nodes.json /etc/deco-monitor/nodes.json
install -m 0644 deploy/systemd/deco-monitor.service deploy/systemd/deco-monitor.timer /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/deco-monitor.service /etc/systemd/system/deco-monitor.timer
systemctl daemon-reload
systemctl start deco-monitor.service
cat /var/lib/deco-monitor/latest.json
systemctl enable --now deco-monitor.timer
```

The timer runs every 30 seconds. The latest snapshot is private to the
service and administrators. It includes `collected_at` as Unix time and an
independent result per node. Treat a snapshot older than 90 seconds as stale.
An HTTP result includes the status, TCP connect time, and time to HTTP
headers. Reachability measures the management path. Check client traffic
and mesh backhaul separately.

Use `systemctl list-timers deco-monitor.timer` to check the schedule and
`journalctl -u deco-monitor.service` to diagnose collector errors. Stop
scheduled checks with `systemctl disable --now deco-monitor.timer`. A
one-shot service normally returns to inactive after writing the snapshot.

## Run the dashboard on the collector host

The dashboard serves node results, six hours of history and a password
sign-in on port 8766. The collector publishes through a dedicated group.
The dashboard account sees a read-only copy of the published data.

Optionally copy `examples/mesh.json` to `/etc/deco-monitor/mesh.json`, using
the same node names as the collector inventory. Each entry can record
a parent node, model, firmware and source. Set `"parent": null` for the main
node. For a satellite with a confirmed uplink, set its `"parent"` to the
upstream node and `"medium"` to `"ethernet"` or `"wifi"`. DecoDash labels
inventory links as recorded. Refresh the inventory after mesh changes.
The dashboard also groups observed failed polls into outage windows and
exports retained samples as CSV.

Inventory edits appear after the next collector poll. Invalid inventory
leaves the reachability results available and displays an error in the map.

```sh
getent group deco-monitor-view >/dev/null || groupadd --system deco-monitor-view
install -d -m 0755 /usr/local/lib/deco-monitor-ui/web
install -d -m 0755 /etc/systemd/system/deco-monitor.service.d
install -m 0644 src/deco_monitor_web.py src/deco_plan.py /usr/local/lib/deco-monitor-ui/
cp -a src/web/. /usr/local/lib/deco-monitor-ui/web/
chmod -R a+rX /usr/local/lib/deco-monitor-ui/web
install -m 0644 deploy/systemd/deco-monitor-dashboard.conf /etc/systemd/system/deco-monitor.service.d/dashboard.conf
install -m 0644 deploy/systemd/deco-monitor-ui.service /etc/systemd/system/
install -m 0644 deploy/systemd/deco-monitor-view.tmpfiles /etc/tmpfiles.d/deco-monitor-view.conf
systemd-tmpfiles --create /etc/tmpfiles.d/deco-monitor-view.conf
```

Set these three fields in `/etc/deco-monitor/dashboard.env` using the monitor
host's verified interface and DNS name:

```ini
DECO_DASHBOARD_BIND=192.0.2.10
DECO_DASHBOARD_NETWORK=192.0.2.0/24
DECO_DASHBOARD_NAME=decodash.home.arpa
```

Generate a dedicated password and write its derived credential as root:

```sh
umask 077
python3 -c 'import getpass,hashlib,json,secrets; salt=secrets.token_bytes(32); password=getpass.getpass("Dashboard password: "); assert password; print(json.dumps(dict(salt=salt.hex(),digest=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000).hex())))' > /etc/deco-monitor/dashboard-login.json
systemctl daemon-reload
systemctl start deco-monitor.service
systemctl enable --now deco-monitor-ui.service
```

Open the monitor host's LAN address with port 8766. LAN sign-in uses plain
HTTP. Use a dedicated password and keep that listener off the public internet.
Changing the credential file requires restarting the dashboard. The service
uses memory-only sessions, valid for eight hours or until sign-out or restart.

If results go stale, check `journalctl -u deco-monitor.service` and the
collector timer. Use `systemctl disable --now deco-monitor-ui.service` to stop
the dashboard. Remove its collector drop-in and reload systemd to stop
publishing dashboard snapshots.

## Controls

The console can send a set of allowlisted actions through a separate root
service on `/run/deco-control/control.sock`. The web process never sees the
root key; it forwards an authenticated request and returns the service's
JSON result. Actions are serialized, require `confirm: true`, and appear in
the console's Recent actions panel. They fall into two groups: **node
actions** (run on a Deco over the root channel) and **local actions** (run
on the DecoDash box itself — the DNS suite and the log feed).

**Node actions** (each confirm-gated, Experimental-badged):

| Action | What it does | Risk |
|---|---|---|
| `node_reboot` | Reboots one node | Clients and downstream nodes drop off for minutes |
| `client_block` | Runtime `wl` MAC denial on every VAP, then deauthenticate | Clears on radio reload or reboot |
| `client_unblock` | Clears every MAC denial on a node | Also clears blocks set elsewhere |
| `radio_trial` | Saves UCI, applies channel/width/power, verifies chanspec, holds, restores, verifies | Every radio on the node reloads twice |
| `radio_apply` | Applies channel/width/power (+ optional country) and **keeps** the change; the reload runs backgrounded and polled on the device, the country is applied live by the wl setter; verifies the chanspec; reports the previous values for rollback | Radios reload once (~20 s outage; minutes of device-side churn on busy nodes); the vendor restores its own config on reboot/resync |
| `radio_country` | Sets the regulatory country for one band live (uci config layer + the wl runtime setter: `down` then immediate `country`); reports the driver readback | Radios bounce (~20 s); the country reverts to the vendor's on reload/reboot — re-apply after those |
| `radio_knobs` | Applies the UCI knobs the Deco app never exposes for one band — client isolation, OFDMA, TxBF, DBDC, beacon interval — through the same backgrounded reload; sends only the values the operator changed and reports the stored readback. The 5 GHz DFS flag is shown read-only until its 0/1 semantics are verified | Radios reload once (~20 s outage); kept until the vendor resyncs or the node reboots; isolate round trip hardware-verified 2026-12-08 on the spare |
| `ssid_toggle` | Writes the vendor Wi-Fi flag and runs `wifi reload` | Reload resets the node's radios and briefly disconnects Wi-Fi clients |
| `led_set` | Writes one LED's sysfs brightness (0–255) on a node; the collector reports the live state of all four LEDs plus the vendor config and daemon presence | sysfs write; transient until the next boot (the vendor leds daemon / rc.local may re-drive it) |
| `wg_server` | Runtime WireGuard server on a node: status/start/stop, add/remove peers, client-config export (LAN-first, masqueraded) | Runtime only — gone at reboot until the v3.4 persistence recipe; inbound exposure is a later, reviewed phase |
| `openvpn` | Vendor OpenVPN server: regenerate certificates (EasyRSA3 on-device), enable/disable (+ the `deco-openvpn` firewall accept rule), and export the client `.ovpn` | Service only starts on a gateway node (Router + main-AP role); regenerated certs invalidate existing client configs |
| `log_status` / `log_ring` / `log_set_remote` | Read syslog state, pull the node's on-device ring, or point the node's remote-syslog target at the DecoDash box (UCI + `log` restart) | `log_set_remote` restarts logging and clears the node's RAM ring |
| `reboot_schedule` | Reads/applies the scheduled-reboot timepoints (the vendor `tsched` table) | A scheduled reboot fires as programmed |
| `wifi_schedule` | Reads/applies the Wi-Fi off-window (the vendor `wifi-schedule` daemon) | The radios genuinely go down inside the window |
| `traffic_stats` | Read-only per-client and monthly traffic counters (`tfstats` + `month_traffic`) | None — read-only; carries real client MACs/usage |
| `upnp` | Enable/disable the UPnP/IGD daemon (writes both `upnpd` configs the init syncs) | Gateway-role only; changes NAT mapping behaviour |
| `ddns` | Configure a dynamic-DNS service (provider, domain, credentials) and start the vendor updater | Stores credentials in plaintext in the node's UCI config; updates need a gateway/WAN |
| `port_forward` | List/add/remove port-forward (DNAT) rules via the shell firewall engine | Adding a rule can expose an internal port to the WAN; firewall restart can briefly interrupt traffic |
| `firewall` | List/add/remove firewall rules (zone input chains); zone policies are read-only | A WAN-input mistake can lock you out; firewall restart can briefly interrupt traffic |
| `qos_status` | Read-only QoS readout (bandwidth, app categories, live shaping, thresholds) | None — read-only; write paths are a later version |
| `dhcp_reservations` | List/add/remove DHCP static leases (the vendor `smartip` path) | Gateway-role; serving needs the gateway DHCP stack |

**Local actions** (run on the DecoDash box, not a Deco): the DNS-suite
management actions (`dns_status`, `dns_add_domain`, `dns_remove_domain`,
`dns_restart`, `dns_add_list`, `dns_update_list`, `dns_remove_list`,
`dns_set_list_enabled`, `dns_set_upstream`) and `log_feed` (the host-local
log ring). DNS changes can block or unblock domains for clients using
the suite, fetch list URLs, or send future queries to a different upstream.
Restarting DNS services can briefly interrupt resolution. The read-only
`log_feed` exposes stored syslog messages, which can contain device and
network details.

Every write path in the UI carries an Experimental badge. Install and run the
control service from this repo's `deploy/`
directory (`install_deco_control.py`); it requires the root key, known hosts
and `deco.env` that the privileged collector already uses. The service
refuses a radio trial that the device itself does not list as a supported
chanspec pair. See [docs/setup.md](docs/setup.md) for a plain-box install
and [docs/trust-model.md](docs/trust-model.md) for what all of this can see.

## Privileged telemetry (root access)

The dashboard understands an optional privileged snapshot with live device
readings. It is produced by `collector/deco_privileged.py`, which reads the nodes over their
owner-authorized root channel and writes one versioned JSON file. The
dashboard never opens a Deco session and keeps working without the file.

Publish it together with the reachability snapshot:

```sh
python3 -Es src/deco_monitor_web.py publish latest.json /run/deco-monitor-view/latest.json \
    --history-db /var/lib/deco-monitor/history.sqlite \
    --inventory /etc/deco-monitor/mesh.json \
    --privileged /var/lib/deco-monitor/privileged.json
```

A missing file leaves the Device state panel in its "not configured" state.
An invalid file sets `privileged_error`, and the rest of the dashboard is
unaffected. The panel marks readings stale after 150 seconds.

Per node the snapshot carries model, board, firmware, hardware, uptime, load
and memory; per band channel, width, chanspec, htmode, power, country, SSID,
key management, TX power, noise, channel utilization, the chanim counters and
the beyond-the-app radio knobs; clients with MAC, IP, band, RSSI, PHY rate
and online time; backhaul links per band (BSSID, RSSI, SNR, noise, rate) and
the parent resolved from the backhaul-AP BSSID; WireGuard readiness (module,
`wg` tool and `/dev/net/tun` present, interfaces when any exist); and
pending UCI changes. The UI can mask client addresses.

The dashboard shows observed Wi-Fi associations ahead of recorded links and
marks old observations as last seen. When there is no observed Wi-Fi uplink,
it uses `mesh.json` for the parent and connection type. An empty Wi-Fi reading
alone leaves the uplink unknown. The current collector measures Wi-Fi links.
Recorded Ethernet has no measured rate or traffic in the dashboard.
Only the collector needs device access.

### Run the collector on the dashboard host

The collector is deployed here (`deco-monitor.service`'s host).
Install the unit and timer from this repo's
`deploy/` directory, then place the tools and secrets:

```sh
install -d -m 0755 /usr/local/lib/deco-privileged/tools
install -d -m 0700 /etc/deco-privileged
# copy the shared toolset into /usr/local/lib/deco-privileged/tools:
#   deco_control.py deco_device.py deco_filepush.py deco_privileged.py
#   deco_root.py deco_root_all.py
# (the control service needs deco_filepush too — a missing file there
#  fails at import time, not at first use)
# copy the root key, known_hosts and deco.env into /etc/deco-privileged
chmod 0600 /etc/deco-privileged/*
install -m 0644 deco-privileged.service deco-privileged.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now deco-privileged.timer
systemctl start deco-privileged.service
```

The unit runs as root with `ProtectSystem=strict`, `NoNewPrivileges`,
`PrivateTmp` and a single writable path (`/var/lib/deco-monitor`). It sets
`DECO_KEY`, `DECO_KNOWN` and `DECO_ENV` into `/etc/deco-privileged`. The
output is `root:deco-monitor-view 0640`, readable by the monitor service.
A Deco reboot drops the installed key (`/etc` is ramfs), and the collector
falls back to the TP-Link ID password in `deco.env`.

### Parity roadmap

The full inventory — every app area, every root-only extra, and the status of
each — is in [docs/feature-map-2026-11-26.md](docs/feature-map-2026-11-26.md).

Live now: reachability and history, fleet overview, live topology, device
state, per-hop backhaul links with measured traffic share, radio and channel
plan (widths, 160 MHz blocks, DFS), utilization/noise/counters with history
charts, backhaul policy knobs, all clients across nodes with signal, PHY and
traffic, per-node LAN/WAN/DNS plus every SSID with its security, client
blocking, node reboot, Wi-Fi toggles and LED controls (live state + On/Off
per LED), and a WireGuard readiness row per node (module, `wg` tool and
`/dev/net/tun` present; interfaces when any exist).

2026-12-08: the device surface was unified — every "open this device" entry
point (fleet row, topology node, node list, mesh card) opens the node's
panel under Device state, which is the single place for facts, telemetry and
controls; the duplicate slide-in drawer is gone. The radio trial and manual
radio forms merged into one Radio control (shared band/channel/width/power,
"Apply & keep" and "Run trial"), and the beyond-the-app knobs from the
device-capability crawl live in the same form under the same band selector.
Every table on the site sorts by clicking a column header — numbers
high↔low, text a↔z, the first click uses the direction that reads best and
a second click flips it — and the sort survives the one-second re-render.
Radio history, per-client traffic, the network/routing read-only inventory,
the action log and LED controls landed 2026-12-07. The write paths live
in the control service and are marked Experimental until proven under
controlled tests.

## Coverage planner

The Coverage view draws a predicted Wi-Fi heatmap per band on your own floor
plans. You place the nodes on the plan, add test nodes to try other spots, and
the console shows the strongest predicted signal at every point. It is a
prediction, not a survey: a multi-wall model with free-space distance loss plus
a loss for every wall, object and floor between node and spot, by material,
and one calibration offset per band. That offset comes from the backhaul signal the placed nodes
measure from each other, so a placement close to reality also gives a better fit.

1. Open **Coverage** and choose **Add floor**. Enter a name and level. Ground is
   level 0, basements use negative levels, and upper floors use positive levels.
   If you already have a plan image, use its aspect ratio for the canvas.
2. Choose **Upload image** on that floor to use a PNG or JPEG up to 4 MiB as a
   background. This step is optional. **Draw room** lets you name a room and
   select its corners in order. Choose **Save room** to close the shape. Use
   **Manage rooms** to remove a room you drew.
3. Choose **Edit placement**, then **Set scale**. Select two points a known
   distance apart and enter that distance in metres. Use **Draw wall** and
   **Add door** to model signal loss. Background images and room outlines are
   visual guides. Walls and doors control the model.
4. Place your Decos or add a test node and choose **Save placement**. Switch
   between **To clients** and **Between nodes** to see predicted signal or
   backhaul PHY rate. Live backhaul readings can calibrate the estimates when
   the optional collector is available.

### Import existing floor plans

To import existing files, use `/etc/deco-monitor/floors/` or pass `--floors`. Start from
`examples/floors/`:

- `floors.json` lists floors (`id`, `name`, `level`, optional `height_m`) and
  the layout each floor uses. Identical floors can share one layout.
- A layout has `size: [width, height]` in any unit, plus optional `outline`,
  `rooms` (`name`, `path`), `walls` and `obstacles`. Paths use straight SVG
  commands only (`M L H V Z`). A wall can be a path or `{"path", "material"}`,
  with material `drywall` (gypsum on studs), `wood`, `glass`, `brick`,
  `concrete`, `metal`, `wood_frame_exterior`, `exterior` or `none`. Set
  `outline_material` for the outer wall (default `exterior`, masonry or
  concrete; use `wood_frame_exterior` for timber-frame houses). An obstacle
  is a closed shape such as a chimney, fireplace or fridge:
  `{"name", "path", "material"}` with `masonry`, `chimney`, `brick`,
  `concrete`, `metal`, `water`, `wood`, `glass` or `none`.
- Each floor can set `slab`, the floor separation below it: `none`, `wood`
  (joists), `wood_pugging` (joists with sand/clay fill or a concrete layer,
  common in older Nordic houses), `concrete` (the default) or
  `reinforced_concrete`.
- A layout can instead, or also, name a `.png`, `.jpg` or `.svg` background
  image in the same directory. An image alone has no walls, so the heatmap
  then ignores wall losses.
- A Home Assistant floorplan `layout.json` with `size`, `rooms` and `walls`
  works unchanged as a layout file; add its outer wall as `outline` in
  `floors.json`. Its `fixtures` become masonry obstacles; list them under
  `obstacles` in `floors.json` to give them other materials.

```sh
install -d -m 0755 /etc/deco-monitor/floors
install -m 0644 floors.json house.json /etc/deco-monitor/floors/
systemctl restart deco-monitor-ui.service
```

Open Coverage, choose Edit placement, then Set scale: click two points whose
real distance you know and enter it in metres. Place each node, then save.
While editing, click any wall or object to set its material, use Draw wall to
add walls the plan lacks, and set the floor separation under Floor separation.
The dashboard stores placement, scale and these material choices in
`/var/lib/deco-monitor-ui/placement.json` through its `StateDirectory`. The
imported floor plan files stay read-only. Browser-created floors, room drawings
and background images are stored in `placement.editor/` beside the placement
file. Back up both paths to preserve your work. When running without systemd,
set `--plan-state ./planner/placement.json` to use a writable directory.

Between nodes simulates backhaul: the colour at each spot is the estimated PHY
rate a node placed there would get from the best placed node, and the plan
draws each current uplink with its predicted and measured rate. Select or
drag a node to see where it could move. To clients simulates client coverage
in dBm. Calibration fits a per-band offset from same-floor links and, when a
measured link goes through a floor, the real slab loss.

## Export stats

Install `deploy/systemd/deco-monitor-export.service` in `/etc/systemd/system/`. Set
`DECO_METRICS_BIND` to the monitor host's LAN address and
`DECO_METRICS_ALLOW` to a quoted list of repeated `--allow <IPv4>` arguments
in `/etc/deco-monitor/export.env`. Enable the unit to serve port 8767.
The endpoint checks the real TCP peer address.

- `/api/metrics` returns a compact JSON snapshot. Use a Zabbix HTTP agent
  item and dependent JSONPath items. For a node named `main`, use
  `$["nodes"]["main"]["up"]` for reachability or
  `$["nodes"]["main"]["http_ms"]` for response time. Check `$.fresh` and
  `$.age_seconds` alongside node values.
- `/metrics` exports Prometheus gauges for freshness, reachability, HTTP
  status and latency. Configure a Prometheus scraper, or use Grafana via
  an existing Zabbix data source.

The console takes layout cues from the
[OPNsense dashboard](https://docs.opnsense.org/manual/dashboard.html)
and uses status history along the lines of
[Grafana’s state timeline](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/state-timeline/).

## Device capabilities

The stock Deco web interface covers system status, logs, reboot and firmware.
The Deco app provides the controls it exposes for bandwidth, Wi-Fi modes,
client preferences and satellite connections. Exact controls depend on the
model, build and network mode. The dashboard provides entry points into
stock management and keeps its polling off-device.

The privileged snapshot adds per-radio channel use, noise and retry
counters, client association and PHY rates, and live backhaul parent and link
quality. Writes go through the control service, not the snapshot; see
[Controls](#controls). None of these capabilities is inferred from an HTTP
reachability sample.

## License and trademarks

DecoDash is released under the MIT license — see [LICENSE](LICENSE).

"TP-Link" and "Deco" are trademarks of TP-Link Technologies Co., Ltd. This
project is an independent, unofficial tool and is not affiliated with,
endorsed by, or sponsored by TP-Link. Those names are used only to describe
the hardware this software works with.
