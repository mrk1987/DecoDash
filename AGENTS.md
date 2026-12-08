# DecoDash — agent guidance

Orientation for humans and coding agents working on this repo — including
the common handover: "set this up on my Raspberry Pi" or "add feature X".

## What this is

DecoDash is a standalone monitoring console and control plane for TP-Link
Deco mesh networks. It has three layers:

1. **Reachability collector** (`src/deco_monitor.py`) — off-device, no
   credentials, HTTP landing-page or ICMP checks on a 30 s timer.
2. **Dashboard** (`src/deco_monitor_web.py` + `src/web/`) — single-page
   console: fleet overview, mesh topology, device state, history, coverage
   planner, log ring. Serves on port 8766 behind a password.
3. **Control plane** (`collector/` + `deploy/`) — optional, owner-
   authorized writes: WireGuard/OpenVPN servers, DNS filtering, firewall,
   port forwarding, QoS bandwidth, DHCP reservations, radio knobs,
   schedules, syslog. A separate service on a root-owned socket; the
   dashboard only forwards authenticated requests.

Python 3.11+, standard library only. No pip packages in the core stack.

## Layout

| Path | Role |
|---|---|
| `src/` | entry-point scripts: `deco_monitor.py` (collector), `deco_monitor_web.py` (dashboard / exporter / publisher), `deco_probe.py` (check primitives), `deco_plan.py` (floor planner), `deco_log_collector.py` (syslog UDP listener) — plus `src/web/` (UI assets) |
| `collector/` | device-side tools over the owner-authorized root channel: `deco_root*.py` (transport), `deco_device.py` (UCI/wl engine), `deco_control.py` (control service), `deco_privileged.py` (live snapshot), `deco_filepush.py` |
| `deploy/` | `install_deco_control.py`, `install_deco_root_key.py`, and `deploy/systemd/` with every unit |
| `docs/` | `setup.md` (plain-box install), `trust-model.md`, `collector.md`, `engineering-standards.md`, `CREDITS.md` |
| `examples/` | `mesh.json`, `nodes.json`, `floors/` — synthetic examples |
| `tests/` | pytest suite; fixtures are synthetic (192.0.2.x, `AA:BB:CC:DD:EE:xx` MACs, `ExampleNet` SSIDs) |

**Asset rule:** `deco_monitor_web.py` resolves its assets as
`Path(__file__).with_name("web")`. The script and `web/` must stay side by
side — that is true in the repo (`src/`) and in the install layout
(`/usr/local/lib/deco-monitor-ui/`). Moving one without the other 404s
every asset.

## Running it on a Pi (the handover recipe)

1. Debian 12/13 or Raspberry Pi OS, Python 3.11+, systemd. A Pi 3 is
   comfortable; 4/5 are plenty.
2. `sudo sh install.sh` — installs the collector timer, the dashboard, and
   offers the DNS filter suite (dnsmasq :53 + stubby DoT) and the syslog
   listener (UDP 514). Config lands in `/etc/deco-monitor` (never
   overwritten), code in `/usr/local/lib/deco-monitor{,-ui}`, units in
   `/etc/systemd/system`.
3. Put the Deco nodes' IPs in `/etc/deco-monitor/nodes.json`; the
   dashboard password was set during install.
4. Open `http://<pi-address>:8766`.
5. Control actions (writes) are separate and optional: root key +
   `deco.env` + `deploy/install_deco_control.py` — see `docs/collector.md`
   and `docs/trust-model.md` before touching any of it.

## Development workflow

- Tests: `python -m pytest tests/ -q` — keep it green.
- Shell: `bash -n install.sh` before committing. (On Windows the `bash`
  alias may be WSL without a distro — use Git Bash's `bash`.)
- Run the dashboard locally without a mesh: build a snapshot, merge the
  extras with `publish`, then serve:

  ```sh
  python src/deco_monitor_web.py publish snap.json out.json \
      --inventory mesh.json --privileged priv.json --survey survey.json
  python src/deco_monitor_web.py serve out.json --port 8799
  ```

  `serve` binds localhost with no auth — fine for screenshots and
  development, never for the LAN (use the `lan` subcommand + units there).
- Docs screenshots: serve demo data, verify the rendered DOM first
  (headless Chrome `--dump-dom`), then capture with `--screenshot` at
  1440x900 and `--virtual-time-budget=12000`. The first capture attempt
  sometimes races the profile lock — retry with a fresh `--user-data-dir`.

## Conventions

- Stdlib only in the core stack; the installers may use paramiko.
- Python floor 3.11 — README, installer and docs must agree.
- LF endings are enforced by `.gitattributes` (`* text=auto eol=lf`);
  binaries are detected and pass through byte-identical.
- Conventional-commit-style messages (`feat:`, `fix:`, `docs:`, ...);
  keep unrelated changes out of a commit.
- The public tree stays free of household data: synthetic fixtures only
  (`192.0.2.0/24`, `ExampleNet*`, `AA:BB:CC:DD:EE:xx`). The full private-
  data list is in `docs/engineering-standards.md`.
- Releases: tag the green public commit (`vX.Y.Z`, annotated) and publish
  a GitHub Release with notes.

## Gotchas (learned the hard way)

- Snapshots are time-based: the dashboard treats data older than 90 s as
  stale. Demo captures need freshly generated data or the image shows
  stale indicators.
- `publish` merges inventory/privileged/survey into the served snapshot;
  `serve` re-reads that file on every request.
- systemd units reference install paths (`/usr/local/lib/...`), never
  repo paths — repo layout changes do not touch them.
- The control service listens on `/run/deco-control/control.sock`
  (root:deco-monitor-view, 0660); the web process only forwards
  authenticated requests to it.
- Chained shell commands can hide failures: verify each pipeline artifact
  (build → scan → test) before committing and pushing.
