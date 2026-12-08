# DecoDash feature map — 2026-11-26

The inventory the console is built against: what the Deco app exposes, what
root access adds, and where each item stands. Update this table when a
capability is added or researched.

Status key:

- **Live** — implemented in the console, fed by the collector.
- **Experimental** — implemented as a write through the control service, but
  not yet proven under controlled tests. The UI carries a badge.
- **Next** — feasible with the current channel; not built yet.
- **Guarded** — a write or trial that still needs a baseline, verification and
  rollback before it belongs in the console.
- **Cloud** — depends on the TP-Link account or app cloud; may not be
  reproducible locally.

## Mesh and system

| Feature | Status | Notes |
| --- | --- | --- |
| Reachability per node | Live | HTTP and ICMP, every 30 s, six hours retained |
| Fleet overview | Live | Per-node tiles with firmware, clients, channels and uplink, plus a client/backhaul split |
| Live topology and parents | Live | Derived from backhaul-AP BSSIDs; inventory fallback |
| Firmware, model, hardware | Live | `getfirm SOFTVERSION/MODEL/HARDVERSION` |
| Uptime, load, memory | Live | `/proc` readings per poll |
| Pending UCI changes | Live | `uci changes wireless` |
| Per-hop link rate, RSSI, SNR, traffic share | Live | Both 5 and 6 GHz links per node |
| Backhaul policy knobs | Live | `repacd` thresholds and `backhaul_optimization` |
| Radio/channel history | Live | Utilisation/noise/client series in SQLite, per-node charts, 6 h |
| Coverage planner | Live | Operator floor plans, node and test-node placement, per-band predicted heatmap calibrated on measured backhaul RSSI. Wall drawing on image-only plans is next |
| Reboot | Experimental | `node_reboot` through the control service |
| LEDs, log export | Next | UCI/Dropbear operations; LED first as a harmless test |
| Firmware upgrade and inventory | Guarded | Stock uploader only; never unattended |

## Clients

| Feature | Status | Notes |
| --- | --- | --- |
| Associated clients per node | Live | `wl assoclist` per band |
| Band, MAC, IP, RSSI, PHY rate, online time | Live | ARP lookup for IPv4 |
| Address masking | Live | Per-viewer toggle |
| Per-client traffic bytes | Live | TX and RX totals per client; cumulative since association |
| Priority, pause/block | Experimental (block) | MAC-deny runtime block per node, plus deauthenticate; clears on reload. Priority still guarded |
| Connection preference / band steering | Guarded | 802.11v request plus deny path; iOS ignores BTM |
| Mesh participation controls | Cloud | App-managed membership |

## Wi-Fi

| Feature | Status | Notes |
| --- | --- | --- |
| SSID, key management, WPA mode | Live | `hostapd_cli get_config`, never the passphrase. Enabled state comes from the vendor `/etc/config/wifi` flags: hostapd reports `state=ENABLED` even for a disabled BSS, so it is not used for that |
| Channel, width, power, country | Live | UCI and live chanspec |
| Utilization, noise, chanim counters | Live | Per band, per poll |
| Available widths and 160 MHz blocks | Live | `wl chanspecs`, six non-overlapping blocks across 5/6 GHz |
| DFS state | Live | 5 GHz `wl dfs_status` |
| Guest and IoT SSIDs | Live | Grouped per node with bands, security and the vendor enable flags. Guest and IoT are configured but currently **off**; the main 6 GHz host SSID is also off |
| SSID/security edits | Experimental (enable/disable) | Vendor Wi-Fi flags plus `wifi reload`; security edits still guarded |
| WPS | Next | Vendor service; verify on the bench first |

## Network and routing

| Feature | Status | Notes |
| --- | --- | --- |
| WAN/LAN addressing, DHCP leases | Live | LAN address/mask, WAN protocol, DNS, lease count, port-forward count per node |
| DHCP reservations | Next | Read first; writes guarded |
| DNS, IPv6, NAT, port forwards | Live (summary) | DNS server, IPv6 assignment, port-forward count; rule detail next |
| Operation mode (router/AP) | Next | Read-only first |
| VPN, QoS, IPTV/VLAN | Cloud | App features with vendor backends |

## Security and parental controls

| Feature | Status | Notes |
| --- | --- | --- |
| Device profiles, filtering, schedules | Cloud | HomeShield/account features |
| Security alerts | Cloud | App notification channel |
| Local blacklist/whitelist state | Next | Read vendor config |

## Radio planning and trials

| Feature | Status | Notes |
| --- | --- | --- |
| Backhaul band usage (measured share) | Live | Short counter sample per poll |
| Per-hop channel plan | Live | 6 GHz has three clean 160 MHz blocks |
| Neighbour scan | Blocked | `wl scan` refused while associated; use a client adapter |
| Guarded channel/width/power trial | Experimental | `radio_trial` saves UCI, applies, verifies chanspec, holds, restores and verifies the restore |
| Backhaul band experiment | Guarded | Force per-hop separation and measure; vendor may override |

## How the data gets here

- Reachability: `deco-monitor.timer` every 30 s, HTTP/ICMP, no credentials.
- Privileged: `deco-privileged.timer` every 60 s, one combined
  status/client/traffic/channel read per node over the owner-authorized root
  channel. The dashboard merges it through `publish --privileged`.
- Controls: `deco-control.service` on `/run/deco-control/control.sock`, root
  and group `deco-monitor-view` (0660); the web process forwards signed-in
  requests only.
- History: reachability and radio series in SQLite.
