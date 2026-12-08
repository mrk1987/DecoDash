"""Publish a privileged Deco snapshot for the DecoDash console.

Runs the cockpit's status and client scripts over the root channel on every
node in a DecoDash `nodes.json` and writes one JSON document. Works on
1.4.3 (the 0xC505 command channel) and on 1.5.1 (the automatic LuCI cache
fallback). The root key is tried first; the TP-Link ID password path is the
fallback.

Usage:
  python tools/deco_privileged.py --nodes ../DecoDash/nodes.json \
      --output work/privileged.json

The snapshot is versioned and read-only: one entry per node with radios,
clients, backhaul, system counters and pending UCI changes. The dashboard
merges it into its own snapshot; nothing here changes the Decos.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deco_device as device
import deco_root_all
from deco_device import DeviceUnavailable, PasswordTransport, RootTransport

VERSION = 1
MAX_CLIENTS = 256
MAX_COUNTERS = 16
RATE_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*Mbps")
KBPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*kbps")
DBM_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*dBm")

COLLECTOR_SCRIPT = device.STATUS_SCRIPT + r"""
echo "SYS|load1|$(cut -d' ' -f1 /proc/loadavg 2>/dev/null)"
echo "SYS|mem_total_kb|$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null)"
echo "SYS|mem_available_kb|$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null)"
echo "SYS|softversion|$(getfirm SOFTVERSION 2>/dev/null)"
echo "SYS|vendor_model|$(getfirm MODEL 2>/dev/null)"
echo "SYS|hardware|$(getfirm HARDVERSION 2>/dev/null)"
for item in "2.4 wl22" "5 wl02" "6 wl11"; do
  set -- $item
  echo "WIFI|$1|ssid|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^ssid=//p' | head -1)"
  echo "WIFI|$1|key_mgmt|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^key_mgmt=//p' | head -1)"
  echo "WIFI|$1|wpa|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^wpa=//p' | head -1)"
done
for item in "2.4 wl21" "5 wl01" "6 wl13"; do
  set -- $item
  echo "BHAP|$1|$(timeout -t 3 wl -i $2 status 2>/dev/null | sed -n 's/^BSSID: \([^[:space:]]*\).*/\1/p' | head -1)"
done
for item in "2.4 wl2" "5 wl0" "6 wl1"; do
  set -- $item
  st=$(timeout -t 3 wl -i $2 status 2>/dev/null)
  echo "BHSTA|$1|bssid|$(printf '%s\n' "$st" | sed -n 's/^BSSID: \([^[:space:]]*\).*/\1/p' | head -1)"
  echo "BHSTA|$1|rssi|$(printf '%s\n' "$st" | sed -n 's/.*RSSI: \([-0-9]*\) dBm.*/\1/p' | head -1)"
  echo "BHSTA|$1|snr|$(printf '%s\n' "$st" | sed -n 's/.*SNR: \([-0-9]*\) dB.*/\1/p' | head -1)"
  echo "BHSTA|$1|noise|$(printf '%s\n' "$st" | sed -n 's/.*noise: \([-0-9]*\) dBm.*/\1/p' | head -1)"
  echo "BHSTA|$1|channel|$(printf '%s\n' "$st" | sed -n 's/.*Channel: \([^[:space:]]*\).*/\1/p' | head -1)"
  echo "BHSTA|$1|rate|$(timeout -t 3 wl -i $2 rate 2>/dev/null)"
done
ts1=$(date +%s)
for item in "2.4 wl2" "5 wl0" "6 wl1"; do
  set -- $item
  echo "BHBYTES|1|$1|$ts1|$(cat /sys/class/net/$2/statistics/rx_bytes 2>/dev/null),$(cat /sys/class/net/$2/statistics/tx_bytes 2>/dev/null)"
done
sleep 3
ts2=$(date +%s)
for item in "2.4 wl2" "5 wl0" "6 wl1"; do
  set -- $item
  echo "BHBYTES|2|$1|$ts2|$(cat /sys/class/net/$2/statistics/rx_bytes 2>/dev/null),$(cat /sys/class/net/$2/statistics/tx_bytes 2>/dev/null)"
done
for item in "5 wl02" "6 wl11"; do
  set -- $item
  echo "DFS|$1|$(timeout -t 3 wl -i $2 dfs_status 2>/dev/null | head -1)"
done
for item in "2.4 wl22" "5 wl02" "6 wl11"; do
  set -- $item
  echo "CHANS|$1|$(timeout -t 4 wl -i $2 chanspecs 2>/dev/null | tr '\n' ',')"
done
for item in "2.4 wl22 main" "5 wl02 main" "6 wl11 main" "2.4 wl23 guest" "5 wl03 guest" "6 wl12 guest" "2.4 wl26 iot" "5 wl06 iot"; do
  set -- $item
  echo "SSID|$1|$3|$2|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^ssid=//p' | head -1)|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^key_mgmt=//p' | head -1)|$(timeout -t 3 hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^wpa=//p' | head -1)|$(timeout -t 3 hostapd_cli -i $2 status 2>/dev/null | sed -n 's/^state=//p' | head -1)|$(uci -q get wireless.$2.disabled)"
done
echo "NET|lan_ip|$(uci -q get network.lan.ipaddr)"
echo "NET|lan_mask|$(uci -q get network.lan.netmask)"
echo "NET|wan_proto|$(uci -q get network.wan.proto)"
echo "NET|wan_ip|$(uci -q get network.wan.ipaddr)"
echo "NET|dns|$(awk '/^nameserver/ && $2 != "0.0.0.0" {print $2}' /etc/resolv.conf 2>/dev/null | head -1)"
echo "NET|ip6|$(uci -q get network.lan.ip6assign)"
echo "NET|lan_proto|$(uci -q get network.lan.proto)"
echo "NET|dhcp_start|$(uci -q get dhcp.lan.start)"
echo "NET|dhcp_limit|$(uci -q get dhcp.lan.limit)"
echo "NET|leases|$(wc -l < /tmp/udhcpd_br-lan.leases 2>/dev/null | tr -d ' ')"
echo "NET|portforwards|$(uci -q show firewall 2>/dev/null | grep -c '=redirect')"
echo "VWIFI|ap|$(uci -q get wifi.ap.enable)|$(uci -q get wifi.ap.enable_2g)|$(uci -q get wifi.ap.enable_5g)|$(uci -q get wifi.ap.enable_6g)"
echo "VWIFI|guest|$(uci -q get wifi.guest.enable)|$(uci -q get wifi.guest.enable_2g)|$(uci -q get wifi.guest.enable_5g)|$(uci -q get wifi.guest.enable_6g)"
echo "POLICY|$(uci -q get repacd.WiFiLink.DaisyChain)|$(uci -q get repacd.config.EnableSON)|$(uci -q get repacd.config.ConfigREMode)|$(uci -q get backhaul_optimization.setting.auto_enable)|$(uci -q get backhaul_optimization.setting.mode)|$(uci -q get repacd.WiFiLink.RateThresholdMin5G)|$(uci -q get repacd.WiFiLink.RateThresholdMax5G)|$(uci -q get repacd.WiFiLink.RSSIThresholdFar_star_5g)"
for item in green red blue colorful; do
  echo "LED|$item|$(cat /sys/class/leds/$item/brightness 2>/dev/null)|$(cat /sys/class/leds/$item/max_brightness 2>/dev/null)"
done
echo "LED_CFG|$(uci -q get leds.settings.enable)|$(uci -q get leds.settings.mode)|$(uci -q get leds.night_mode.enable)|$(uci -q get leds.night_mode.time_begin)|$(uci -q get leds.night_mode.time_end)"
echo "LED_DAEMON|$(ps w | grep -c '[/]usr/bin/leds')"
echo "VPN|module|$(lsmod 2>/dev/null | grep -cw '^wireguard ')"
echo "VPN|tun|$( [ -c /dev/net/tun ] && echo 1 || echo 0)"
echo "VPN|tool|$(command -v wg >/dev/null 2>&1 && echo 1 || echo 0)"
wg_out=$(timeout -t 5 wg show 2>/dev/null); wg_rc=$?
echo "VPN|show_rc|$wg_rc"
echo "VPN|show|$(printf '%s' "$wg_out" | head -c 300 | tr '\n' ';' | tr '\r' ' ')"
echo "MARK|clients"
""" + device.CLIENTS_SCRIPT

ZERO_MAC = "00:00:00:00:00:00"


def number(pattern, text):
    match = pattern.search(text or "")
    return float(match.group(1)) if match else None


def bounded(value, limit=120):
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] or None


def split_output(text):
    marker = "MARK|clients"
    head, _, tail = text.partition(marker)
    return head, tail


def parse_chanspec_list(text):
    """Parse a `wl chanspecs` dump into (channel, width) pairs."""
    pairs = set()
    for token in (text or "").split(","):
        match = re.match(r"^(?:6g)?(\d+)([lu])?(?:/(\d+))?\s*\(0x[0-9a-fA-F]+\)$",
                         token.strip())
        if not match:
            continue
        channel = int(match.group(1))
        if match.group(3):
            width = int(match.group(3))
        elif match.group(2):
            width = 40
        else:
            width = 20
        pairs.add((channel, width))
    return sorted(pairs)


def twin_blocks(band, pairs):
    """Return the non-overlapping 160 MHz blocks as 'start-end' strings."""
    blocks = set()
    for channel, width in pairs:
        if width != 160:
            continue
        if band == "6":
            start = ((channel - 1) // 32) * 32 + 1
            blocks.add((start, start + 28))
        elif band == "5" and 36 <= channel <= 64:
            blocks.add((36, 64))
    return ["%d-%d" % block for block in sorted(blocks)]


def traffic_rates(samples):
    """Bytes-per-second and share per backhaul STA from two counter samples."""
    rates = {}
    for band in ("2.4", "5", "6"):
        first = samples.get((1, band))
        second = samples.get((2, band))
        if not first or not second:
            continue
        ts1, rx1, tx1 = first
        ts2, rx2, tx2 = second
        seconds = max(1, ts2 - ts1)
        rates[band] = {
            "rx_bps": max(0, rx2 - rx1) * 8 // seconds,
            "tx_bps": max(0, tx2 - tx1) * 8 // seconds,
        }
    total = sum(row["rx_bps"] + row["tx_bps"] for row in rates.values())
    for row in rates.values():
        row["share_pct"] = (round(100 * (row["rx_bps"] + row["tx_bps"]) / total, 1)
                            if total else 0.0)
    return rates


def band_entry(name, entry, clients_band, wifi, live, uci, extra):
    chanim = live.get("chanim") or {}
    counters = {
        key: value for key, value in chanim.items()
        if isinstance(value, int) and key != "chan_util"
    }
    pairs = extra.get("pairs") or []
    knobs = {key: bounded(uci.get(key), 24)
             for key in device.RADIO_KNOBS
             if (uci.get(key) or "").strip()}
    return {
        "knobs": knobs,
        "dev": bounded(entry.get("dev"), 12),
        "vap": bounded(entry.get("vap"), 12),
        "bssid": bounded((clients_band or {}).get("bssid"), 17),
        "ssid": bounded((wifi.get(name) or {}).get("ssid"), 64),
        "channel": live.get("channel"),
        "width": live.get("width"),
        "chanspec": bounded(live.get("chanspec"), 40),
        "htmode": bounded(uci.get("htmode"), 12),
        "power": bounded(uci.get("txpower"), 12),
        "country": bounded(uci.get("country"), 8),
        "key_mgmt": bounded((wifi.get(name) or {}).get("key_mgmt"), 32),
        "wpa": bounded((wifi.get(name) or {}).get("wpa"), 4),
        "txpwr_dbm": number(DBM_RE, live.get("txpwr")),
        "noise_dbm": live.get("noise_dbm"),
        "util_pct": chanim.get("chan_util"),
        "clients": live.get("clients"),
        "counters": dict(list(counters.items())[:MAX_COUNTERS]),
        "dfs": bounded(((extra.get("dfs") or "").split(" time")[0]).removeprefix("state "), 40),
        "widths": sorted({width for _, width in pairs}),
        "supported": [[channel, width] for channel, width in pairs[:128]],
        "blocks160": twin_blocks(name, pairs),
    }


def rate_mbps(value):
    """Client rates come as '27000 kbps - 5500 kbps'; take the first."""
    match = RATE_RE.search(value or "")
    if match:
        return float(match.group(1))
    match = KBPS_RE.search(value or "")
    if match:
        return round(float(match.group(1)) / 1000, 1)
    return None


def client_entry(client):
    return {
        "mac": bounded(client.get("mac"), 17),
        "ip": bounded(client.get("ip"), 45),
        "band": bounded(client.get("band"), 4),
        "rssi": client.get("rssi"),
        "phy_mbps": rate_mbps(client.get("rate")),
        "chanspec": bounded(client.get("chanspec"), 40),
        "online_s": client.get("online_s"),
        "tx_bytes": client.get("tx_bytes"),
        "rx_bytes": client.get("rx_bytes"),
    }


def system_values(text):
    system = {"uptime_s": None, "load1": None, "mem_total_kb": None,
              "mem_available_kb": None, "softversion": None,
              "vendor_model": None, "hardware": None}
    wifi = {}
    backhaul = {"links": {}, "aps": {}, "parent": None,
                "parent_band": None, "band": None}
    extras = {}
    samples = {}
    policy = {}
    network = {}
    networks = []
    vendor = {}
    leds = {"states": {}, "config": {}, "daemon": None}
    vpn = {"module": None, "tun": None, "tool": None, "show": None,
           "show_rc": None}
    policy_keys = ("daisy_chain", "enable_son", "re_mode", "auto_enable",
                   "optimization_mode", "rate_min_5g", "rate_max_5g",
                   "rssi_far_5g")
    for raw in text.splitlines():
        parts = [part.strip() for part in raw.strip().split("|")]
        if parts[0] == "SYS" and len(parts) >= 3:
            key = parts[1]
            if key in ("softversion", "vendor_model", "hardware"):
                system[key] = bounded(parts[2], 120)
            elif key in ("load1", "mem_total_kb", "mem_available_kb"):
                try:
                    system[key] = float(parts[2])
                except ValueError:
                    pass
        elif parts[0] == "WIFI" and len(parts) >= 4:
            wifi.setdefault(parts[1], {})[parts[2]] = parts[3] or None
        elif parts[0] == "BHAP" and len(parts) >= 3:
            if parts[2] and parts[2].lower() != ZERO_MAC:
                backhaul["aps"][parts[1]] = parts[2]
        elif parts[0] == "BHSTA" and len(parts) >= 4:
            field, value = parts[2], parts[3]
            if not value:
                continue
            link = backhaul["links"].setdefault(parts[1], {})
            if field in ("rssi", "snr", "noise"):
                try:
                    link[field] = int(value)
                except ValueError:
                    pass
            else:
                link[field] = bounded(value, 40)
        elif parts[0] == "BHBYTES" and len(parts) >= 5:
            try:
                sample = int(parts[1])
                stamp = int(parts[3])
                rx, tx = (int(item) for item in parts[4].split(",", 1))
            except (ValueError, TypeError):
                continue
            samples[(sample, parts[2])] = (stamp, rx, tx)
        elif parts[0] == "DFS" and len(parts) >= 3:
            extras.setdefault(parts[1], {})["dfs"] = bounded(parts[2], 40)
        elif parts[0] == "CHANS" and len(parts) >= 3:
            extras.setdefault(parts[1], {})["pairs"] = parse_chanspec_list(parts[2])
        elif parts[0] == "POLICY":
            for key, value in zip(policy_keys, parts[1:]):
                if value:
                    policy[key] = bounded(value, 40)
        elif parts[0] == "NET" and len(parts) >= 3:
            network[parts[1]] = bounded(parts[2], 120)
        elif parts[0] == "VWIFI" and len(parts) >= 6:
            vendor[parts[1]] = {"enable": parts[2] or None, "2g": parts[3] or None,
                                "5g": parts[4] or None, "6g": parts[5] or None}
        elif parts[0] == "LED" and len(parts) >= 3:
            state = leds["states"].setdefault(bounded(parts[1], 12) or "", {})
            for field, value in (("brightness", parts[2]),
                                 ("max_brightness",
                                  parts[3] if len(parts) > 3 else None)):
                try:
                    state[field] = int(value)
                except (TypeError, ValueError):
                    state[field] = None
        elif parts[0] == "LED_CFG":
            for key, value in zip(("enable", "mode", "night", "night_begin",
                                   "night_end"), parts[1:]):
                if value:
                    leds["config"][key] = bounded(value, 16)
        elif parts[0] == "LED_DAEMON":
            try:
                leds["daemon"] = bool(int(parts[1]))
            except (IndexError, ValueError):
                leds["daemon"] = None
        elif parts[0] == "VPN" and len(parts) >= 3:
            if parts[1] in ("module", "tun", "tool"):
                vpn[parts[1]] = parts[2] == "1"
            elif parts[1] == "show":
                vpn["show"] = bounded("|".join(parts[2:]), 400)
            elif parts[1] == "show_rc":
                try:
                    vpn["show_rc"] = int(parts[2])
                except ValueError:
                    pass
        elif parts[0] == "SSID" and len(parts) >= 8:
            disabled = parts[8] if len(parts) > 8 else None
            state = bounded(parts[7], 20)
            networks.append({
                "band": bounded(parts[1], 4),
                "role": bounded(parts[2], 8),
                "vap": bounded(parts[3], 12),
                "ssid": bounded(parts[4], 64),
                "key_mgmt": bounded(parts[5], 32),
                "wpa": bounded(parts[6], 4),
                "state": state,
                "disabled": bounded(disabled, 2),
                "enabled": (disabled == "0") if disabled in ("0", "1")
                else state == "ENABLED",
            })
    for band, link in list(backhaul["links"].items()):
        if (link.get("bssid") or "").lower() in ("", ZERO_MAC):
            backhaul["links"].pop(band)
        elif backhaul["band"] is None:
            backhaul["band"] = band
    for band, row in traffic_rates(samples).items():
        link = backhaul["links"].get(band)
        if link:
            link.update(row)
    role_section = {"main": "ap", "guest": "guest"}
    band_key = {"2.4": "2g", "5": "5g", "6": "6g"}
    for entry in networks:
        flags = vendor.get(role_section.get(entry["role"]))
        if not flags:
            continue
        if flags.get("enable") == "0":
            entry["enabled"] = False
        elif flags.get(band_key.get(entry["band"])) is not None:
            entry["enabled"] = flags[band_key[entry["band"]]] == "1"
    return system, wifi, backhaul, extras, policy, network, networks, leds, vpn


def build_node(name, address, text, now=None):
    """Turn one collector output into a dashboard node entry."""
    now = time.time() if now is None else now
    status_text, clients_text = split_output(text)
    status = device.parse_status(status_text, now=now)
    clients = device.parse_clients(clients_text)
    system, wifi, backhaul, extras, policy, network, networks, leds, vpn = system_values(status_text)
    system["uptime_s"] = status.get("uptime_s")
    bands = {}
    for band_name, entry in status.get("bands", {}).items():
        bands[band_name] = band_entry(
            band_name, entry, clients["bands"].get(band_name), wifi,
            entry.get("live") or {}, entry.get("uci") or {},
            extras.get(band_name) or {},
        )
        main_network = next((item for item in networks
                             if item["band"] == band_name
                             and item["role"] == "main"), None)
        bands[band_name]["ssid_enabled"] = (main_network["enabled"]
                                            if main_network else None)
    return {
        "node": name,
        "address": address,
        "read_at": now,
        "model": bounded(system.get("vendor_model") or status.get("model"), 64),
        "board": bounded(status.get("model"), 64),
        "firmware": bounded(system.get("softversion") or status.get("release"), 120),
        "firmware_release": bounded(status.get("release"), 120),
        "hardware": bounded(system.get("hardware"), 16),
        "target": bounded(status.get("target"), 64),
        "uptime_s": status.get("uptime_s"),
        "system": system,
        "bands": bands,
        "clients": [client_entry(client) for client in clients["clients"][:MAX_CLIENTS]],
        "backhaul": backhaul,
        "backhaul_policy": policy,
        "network": network,
        "networks": networks,
        "leds": leds,
        "vpn": vpn if any(value is not None for value in vpn.values()) else None,
        "pending_changes": [bounded(change, 120)
                            for change in status.get("pending_changes", [])][:16],
        "error": None,
    }


def resolve_backhauls(nodes):
    """Name each backhaul parent from the parent's backhaul-AP BSSID.

    The primary band is the matching link with the largest measured traffic
    share, so the map and device view agree with what the mesh is using.
    """
    index = {}
    for name, node in nodes.items():
        aps = ((node.get("backhaul") or {}).get("aps") or {})
        for band, bssid in aps.items():
            index.setdefault(bssid.lower(), (name, band))
    for name, node in nodes.items():
        backhaul = node.get("backhaul") or {}
        candidates = []
        for band, link in (backhaul.get("links") or {}).items():
            match = index.get((link.get("bssid") or "").lower())
            if match and match[0] != name:
                candidates.append((band, link, match))
        if not candidates:
            continue
        band, _link, match = max(
            candidates, key=lambda item: item[1].get("share_pct") or 0)
        backhaul["parent"] = match[0]
        backhaul["parent_band"] = match[1]
        backhaul["band"] = band


def load_nodes(path):
    contents = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = contents.get("nodes") if isinstance(contents, dict) else contents
    if not isinstance(entries, list):
        raise ValueError("nodes file must contain a node list")
    nodes = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("address"):
            raise ValueError("every node needs a name and an address")
        nodes.append({"name": str(entry["name"])[:64],
                      "address": str(entry["address"])[:64]})
    if not nodes:
        raise ValueError("nodes file is empty")
    return nodes


def collect_one(entry, timeout):
    address = entry["address"]
    try:
        transport = RootTransport(host=address)
        with transport:
            return transport.run(COLLECTOR_SCRIPT, timeout=timeout)
    except DeviceUnavailable:
        transport = PasswordTransport(host=address)
        with transport:
            return transport.run(COLLECTOR_SCRIPT, timeout=timeout)


def collect(nodes, timeout=70):
    result = {}
    for entry in nodes:
        try:
            text = collect_one(entry, timeout)
            result[entry["name"]] = build_node(entry["name"], entry["address"], text)
        except Exception as exc:
            result[entry["name"]] = {
                "node": entry["name"], "address": entry["address"],
                "error": bounded("%s: %s" % (type(exc).__name__, exc), 300),
            }
    resolve_backhauls(result)
    return {"version": VERSION, "collected_at": time.time(),
            "source": "root", "nodes": result}


def write_snapshot(snapshot, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(snapshot, allow_nan=False, separators=(",", ":")).encode()
    handle = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            handle = Path(stream.name)
            stream.write(payload)
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o640)
        handle.replace(path)
    finally:
        if handle is not None:
            handle.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=70)
    args = parser.parse_args()
    deco_root_all.load_env_file(deco_root_all.DEFAULT_ENV)
    snapshot = collect(load_nodes(args.nodes), timeout=args.timeout)
    write_snapshot(snapshot, args.output)
    failed = [name for name, node in snapshot["nodes"].items() if node.get("error")]
    print("wrote %s: %d node(s), %d failed" %
          (args.output, len(snapshot["nodes"]), len(failed)))
    for name in failed:
        print("  %s: %s" % (name, snapshot["nodes"][name]["error"]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
