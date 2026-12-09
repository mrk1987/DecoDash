# Live telemetry: the privileged collector

The stock dashboard works from HTTP reachability checks alone. To get the live
per-radio signal, backhaul rates, channels, clients and the device controls, the
dashboard needs a **privileged snapshot** collected over a root channel on each
Deco.

> **This requires root on your Deco nodes.** The root route — a file-write to
> root over the device's `tmpsvr` debug path on TCP 20001 — was discovered and
> disclosed by **CPlusPlus17** in
> [`deco-filepush-disclosure`](https://github.com/CPlusPlus17/deco-filepush-disclosure).
> DecoDash only builds on it. See [CREDITS.md](CREDITS.md). Only do this on
> hardware you own; see [SECURITY.md](../SECURITY.md).

## What the collector does

`collector/deco_privileged.py` connects to each node over SSH using a key that
was installed once, runs a read-only `wl`/`uci`/`hostapd_cli` survey, and writes
one versioned JSON file (`privileged.json`). The dashboard's `publish` step folds
that into the snapshot it serves.

`collector/deco_root_all.py` is what installs and maintains root access. It:

1. proves root once using your **TP-Link ID** account password over TCP 20001,
2. appends your SSH public key to the Deco's `/etc/dropbear/authorized_keys`,
   **preserving the vendor key**,
3. backs up the original `authorized_keys` so the change is reversible, and
4. reads the file back and verifies key authentication.

It changes nothing else on the device.

## One-time rooting

Run these on the collector host (or any machine that can reach the Decos). Keep
the TP-Link ID password in the environment, not on the command line.

```sh
# 1. Find Decos that expose the debug port on your management subnet.
python collector/deco_root_all.py --scan 192.168.68.0/24

# 2. Install the key on each node (preserves the vendor key, backs up the original).
export DECO_EMAIL='you@example.com'
export DECO_PASSWORD='your-tp-link-id-password'
python collector/deco_root_all.py --hosts 192.168.68.1,192.168.68.2 --apply

# Verify, without changing anything:
python collector/deco_root_all.py --hosts 192.168.68.1,192.168.68.2 --check
```

To undo it on one node, restoring the saved `authorized_keys`:

```sh
python collector/deco_root_all.py --rollback 192.168.68.2
```

## Deploy the collector and keep it healthy

The systemd units in `deploy/` run the collector and self-heal the key after a
Deco reboots (a reboot gives the node a new host key and drops the installed
key):

- `deco-privileged.service` / `.timer` — runs the survey every ~60 s, writes
  `privileged.json`, and, if a run reports a host-key or `known_hosts` error,
  immediately starts the self-heal instead of waiting for its timer.
- `deco-root-key.service` / `.timer` — re-installs the key with
  `deco_root_all.py --ensure`.
- `deco-control.service` — the root control socket for the dashboard's write
  actions (channel/width/radio changes, client steering). See below.

Install paths and the credential files live under `/etc/deco-privileged/`:

```
/etc/deco-privileged/deco_root_key      # the passwordless SSH private key (0600)
/etc/deco-privileged/known_hosts.json   # pinned host keys
/etc/deco-privileged/deco.env           # DECO_EMAIL / DECO_PASSWORD for self-heal
```

None of these belong in version control — the `.gitignore` excludes them.

The reference deployment runs the collector in a small Linux container next to
the dashboard. `deploy/install_deco_root_key.py` and
`deploy/install_deco_control.py` automate that for a **Proxmox LXC** reached over
SSH to the PVE host; point them at your own host with `DECO_PVE_HOST` and
`DECO_CTID`. If you run elsewhere, copy the tool files and units into place
yourself and enable the timers.
Both helpers require a trusted entry for the exact host in
`DECO_PVE_HOST` in the current user's `~/.ssh/known_hosts`. Before using
them, connect with your regular SSH client and verify the fingerprint
against the Proxmox host console.

## Controls

With `deco-control.service` running, the dashboard can send a small set of
**allowlisted, validated** actions over a root-owned Unix socket
(`/run/deco-control/control.sock`): reboot a node, block/unblock a client, run a
guarded radio trial (apply a channel/width, verify, hold, then restore), and
toggle an SSID. The web process never holds the root key — it forwards an
authenticated request to the control service, which owns it.
