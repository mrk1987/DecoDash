"""Serve the stock monitor snapshot through a loopback-only dashboard."""

import argparse
from collections import deque
import csv
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
from io import StringIO
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import secrets
import tempfile
import threading
import time
from urllib.parse import parse_qs

import deco_plan


ASSETS = Path(__file__).with_name("web")
ASSET_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/coverage.js": ("coverage.js", "text/javascript; charset=utf-8"),
    "/brand/decodash-icon.svg": ("brand/decodash-icon.svg", "image/svg+xml"),
}
# Served before sign-in: the login page uses the stylesheet, logos and icons.
PUBLIC_ASSETS = {"/dashboard.css", "/brand/decodash-icon.svg"}
FLOORS_DIR = Path("/etc/deco-monitor/floors")
PLAN_STATE = Path("/var/lib/deco-monitor-ui/placement.json")
SESSION_SECONDS = 8 * 60 * 60
PASSWORD_ITERATIONS = 600000
MAX_SNAPSHOT_BYTES = 64 * 1024
MAX_DASHBOARD_BYTES = 1024 * 1024
HISTORY_SECONDS = 6 * 60 * 60
HISTORY_LIMIT = 721
RADIO_POINTS = 240
CONTROL_SOCKET = Path("/run/deco-control/control.sock")
# The control service's reload budget alone runs ~450 s ((TRIES+1) * steps *
# window seconds); the caller must outlive the worst case, or a write that
# completes on the device looks like a failure to the operator.
CONTROL_TIMEOUT = 540
MAX_ACTION_BYTES = 4096
ACTION_LOG = 40
ACTION_NAMES = frozenset({"node_reboot", "client_block", "client_unblock",
                          "radio_trial", "radio_apply", "radio_country",
                          "radio_knobs", "ssid_toggle", "led_set",
                          "wg_server", "dns_status", "dns_add_domain",
                          "dns_remove_domain", "dns_restart", "dns_add_list",
                          "dns_update_list", "dns_remove_list",
                          "dns_set_list_enabled", "dns_set_upstream",
                           "log_status", "log_ring", "log_set_remote",
                           "log_feed", "reboot_schedule", "wifi_schedule",
                           "traffic_stats", "upnp", "ddns",
                           "port_forward", "firewall", "qos_status",
                           "dhcp_reservations", "openvpn", "qos_set"})
# The UCI knobs the Deco app never exposes (collector/deco_device.py
# RADIO_KNOBS); the control service validates values.
RADIO_KNOBS = ("isolate", "ofdma_on", "txbf_on", "dbdc_enable",
               "beacon_int", "blockdfslist")


def metrics_snapshot(payload):
    reading = json.loads(payload)
    age = max(0, round(time.time() - reading["collected_at"], 3))
    return {
        "collected_at": reading["collected_at"],
        "age_seconds": age,
        "fresh": int(age <= 90),
        "nodes": {
            node["name"]: {
                "up": int(node["up"]),
                "http_code": node.get("status") or 0,
                "http_ms": node.get("http_ms"),
                "tcp_ms": node.get("tcp_ms"),
            }
            for node in reading["nodes"]
        },
    }


def prometheus(metrics):
    lines = [
        "# TYPE deco_snapshot_age_seconds gauge",
        f"deco_snapshot_age_seconds {metrics['age_seconds']}",
        "# TYPE deco_snapshot_fresh gauge",
        f"deco_snapshot_fresh {metrics['fresh']}",
    ]
    fields = (
        ("up", "deco_node_up", 1),
        ("http_code", "deco_node_http_status", 1),
        ("http_ms", "deco_node_http_seconds", 1000),
        ("tcp_ms", "deco_node_tcp_seconds", 1000),
    )
    for field, metric, divisor in fields:
        lines.append(f"# TYPE {metric} gauge")
        for name, values in metrics["nodes"].items():
            if values[field] is not None:
                sample = values[field] if divisor == 1 else values[field] / divisor
                label = json.dumps(name, ensure_ascii=False)
                lines.append(f'{metric}{{node={label}}} {sample}')
    return ("\n".join(lines) + "\n").encode()


def snapshot_bytes(path, limit=MAX_SNAPSHOT_BYTES):
    with path.open("rb") as stream:
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Snapshot exceeds size limit")
    return payload


def retained_history(database, snapshot):
    at = snapshot["collected_at"]
    entries = {
        node["name"]: [node["up"], node.get("http_ms")]
        for node in snapshot["nodes"]
    }
    db = sqlite3.connect(database)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS polls (at REAL PRIMARY KEY, readings TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO polls VALUES (?, ?)",
                   (at, json.dumps(entries, allow_nan=False, separators=(",", ":"))))
        db.execute("DELETE FROM polls WHERE at < ? OR at > ?", (at - HISTORY_SECONDS, at))
        db.commit()
        rows = db.execute("SELECT at, readings FROM polls ORDER BY at DESC LIMIT ?",
                          (HISTORY_LIMIT,)).fetchall()
    finally:
        db.close()
    history = {name: [] for name in entries}
    for observed, readings in reversed(rows):
        for name, (reachable, delay) in json.loads(readings).items():
            if name in history:
                history[name].append([round(observed, 3), reachable, delay])
    return history


def retained_radio_history(database, snapshot):
    """Store per-band utilisation, noise and clients from the privileged data."""
    privileged = snapshot.get("privileged") or {}
    nodes = privileged.get("nodes") or {}
    at = snapshot.get("collected_at")
    readings = {}
    for name, node in nodes.items():
        if not isinstance(node, dict) or node.get("error"):
            continue
        bands = {}
        for band, entry in (node.get("bands") or {}).items():
            if isinstance(entry, dict):
                bands[band] = [entry.get("util_pct"), entry.get("noise_dbm"),
                               entry.get("clients")]
        if bands:
            readings[name] = bands
    if not readings:
        return {}
    db = sqlite3.connect(database)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS radio (at REAL PRIMARY KEY, readings TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO radio VALUES (?, ?)",
                   (at, json.dumps(readings, allow_nan=False, separators=(",", ":"))))
        db.execute("DELETE FROM radio WHERE at < ? OR at > ?", (at - HISTORY_SECONDS, at))
        db.commit()
        rows = db.execute("SELECT at, readings FROM radio ORDER BY at DESC LIMIT ?",
                          (HISTORY_LIMIT,)).fetchall()
    finally:
        db.close()
    history = {}
    for observed, payload in reversed(rows):
        for name, bands in json.loads(payload).items():
            node = history.setdefault(name, {})
            for band, values in bands.items():
                node.setdefault(band, []).append([round(observed, 3), *values])
    for node in history.values():
        for band, samples in node.items():
            if len(samples) > RADIO_POINTS:
                last_index = len(samples) - 1
                node[band] = [
                    samples[index * last_index // (RADIO_POINTS - 1)]
                    for index in range(RADIO_POINTS)
                ]
    return history


def inventory_data(path, snapshot):
    if path is None or not path.exists():
        return {}
    contents = json.loads(snapshot_bytes(path))
    if not isinstance(contents, dict):
        raise ValueError("Mesh inventory must be an object keyed by node name")
    known = {node["name"] for node in snapshot["nodes"]}
    result = {}
    for name, entry in contents.items():
        if (name not in known or not isinstance(entry, dict) or
                not entry.keys() <= {"parent", "medium", "model", "firmware", "source"} or
                any(value is not None and (not isinstance(value, str) or len(value) > 120)
                    for value in entry.values())):
            raise ValueError(f"Invalid mesh inventory entry: {name}")
        if entry.get("parent") is not None and entry["parent"] not in known:
            raise ValueError(f"Unknown upstream node: {name}")
        if "medium" in entry and (entry["medium"] not in ("ethernet", "wifi")
                                  or not entry.get("parent")):
            raise ValueError(f"Invalid backhaul medium or missing upstream node: {name}")
        result[name] = entry
    for name in result:
        seen = {name}
        parent = result[name].get("parent")
        while parent is not None:
            if parent in seen:
                raise ValueError(f"Cycle in mesh inventory: {name}")
            seen.add(parent)
            parent = result.get(parent, {}).get("parent")
    return result


def history_csv(payload):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("timestamp_unix", "node", "reachable", "http_ms"))
    readings = json.loads(payload).get("history", {})
    for name, samples in readings.items():
        for at, up, delay in samples:
            writer.writerow((at, name, int(up), delay))
    return output.getvalue().encode()


PRIVILEGED_MAX_BYTES = 512 * 1024
SURVEY_MAX_BYTES = 512 * 1024
SURVEY_MAX_BSS_PER_NODE = 160
BAND_KEYS = ("2.4", "5", "6")


def text(value, limit=120):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A text field is not a string")
    value = value.strip()
    return value[:limit] or None


def number(value):
    if value is None:
        return None
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value)):
        raise ValueError("A numeric field is invalid")
    return value


def integer(value, low=None, high=None):
    value = number(value)
    if value is None:
        return None
    value = int(value)
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError("A numeric field is out of range")
    return value


def identifier(value):
    value = text(value, 64)
    if value is None:
        return None
    if not all(char.isalnum() or char in "-_.:" for char in value):
        raise ValueError("An identifier has unexpected characters")
    return value


def supported_pairs(value):
    """Keep only real (channel, width) pairs the device reported."""
    pairs = []
    seen = set()
    for pair in (value or [])[:256]:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2
                and isinstance(pair[0], int) and not isinstance(pair[0], bool)
                and isinstance(pair[1], int) and not isinstance(pair[1], bool)):
            continue
        if not 1 <= pair[0] <= 600 or pair[1] not in (20, 40, 80, 160):
            continue
        key = (pair[0], pair[1])
        if key in seen:
            continue
        seen.add(key)
        pairs.append([pair[0], pair[1]])
    return pairs[:128]


def privileged_band(entry):
    if not isinstance(entry, dict):
        raise ValueError("A band entry is not an object")
    counters = []
    for key, value in (entry.get("counters") or {}).items():
        if len(counters) >= 16:
            break
        counters.append([identifier(key), integer(value, -1000)])
    knobs_in = entry.get("knobs") if isinstance(entry.get("knobs"), dict) else {}
    knobs = {}
    for key in RADIO_KNOBS:
        value = text(knobs_in.get(key), 24)
        if value is not None:
            knobs[key] = value
    return {
        "bssid": text(entry.get("bssid"), 17),
        "ssid": text(entry.get("ssid"), 64),
        "channel": integer(entry.get("channel"), 0, 600),
        "width": integer(entry.get("width"), 1, 320),
        "chanspec": text(entry.get("chanspec"), 40),
        "htmode": text(entry.get("htmode"), 12),
        "power": text(entry.get("power"), 12),
        "country": text(entry.get("country"), 8),
        "key_mgmt": text(entry.get("key_mgmt"), 32),
        "wpa": text(entry.get("wpa"), 4),
        "txpwr_dbm": number(entry.get("txpwr_dbm")),
        "noise_dbm": integer(entry.get("noise_dbm"), -120, 0),
        "util_pct": integer(entry.get("util_pct"), 0, 100),
        "clients": integer(entry.get("clients"), 0, 4096),
        "counters": dict(counters),
        "knobs": knobs,
        "dfs": text(entry.get("dfs"), 40),
        "ssid_enabled": (entry.get("ssid_enabled")
                         if isinstance(entry.get("ssid_enabled"), bool) else None),
        "widths": sorted({window for window in (entry.get("widths") or [])
                          if window in (20, 40, 80, 160)})[:4],
        "supported": supported_pairs(entry.get("supported")),
        "blocks160": [block for block in (entry.get("blocks160") or [])[:8]
                      if isinstance(block, str)
                      and re.fullmatch(r"\d{1,3}-\d{1,3}", block)],
    }


def privileged_policy(entry):
    if not isinstance(entry, dict):
        return {}
    result = {}
    for key, value in list(entry.items())[:12]:
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,24}", key):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        text_value = str(value).strip()[:40]
        if text_value:
            result[key] = text_value
    return result


def privileged_client(entry, bands):
    if not isinstance(entry, dict):
        raise ValueError("A client entry is not an object")
    mac = text(entry.get("mac"), 17)
    if mac is None:
        raise ValueError("A client entry has no MAC address")
    band = text(entry.get("band"), 4)
    if band not in bands:
        band = None
    return {
        "mac": mac,
        "ip": text(entry.get("ip"), 45),
        "band": band,
        "rssi": integer(entry.get("rssi"), -120, 0),
        "phy_mbps": number(entry.get("phy_mbps")),
        "chanspec": text(entry.get("chanspec"), 40),
        "online_s": integer(entry.get("online_s"), 0),
        "tx_bytes": integer(entry.get("tx_bytes"), 0),
        "rx_bytes": integer(entry.get("rx_bytes"), 0),
    }


def privileged_backhaul(entry, known, bands):
    if not isinstance(entry, dict):
        raise ValueError("A backhaul entry is not an object")
    parent = text(entry.get("parent"), 64)
    if parent not in known:
        parent = None
    links = {}
    for band, link in (entry.get("links") or {}).items():
        if band not in bands or not isinstance(link, dict):
            continue
        links[band] = {
            "bssid": text(link.get("bssid"), 17),
            "channel": text(link.get("channel"), 40),
            "rssi": integer(link.get("rssi"), -120, 0),
            "snr": integer(link.get("snr"), 0, 100),
            "noise": integer(link.get("noise"), -120, 0),
            "rate": text(link.get("rate"), 40),
            "rx_bps": number(link.get("rx_bps")),
            "tx_bps": number(link.get("tx_bps")),
            "share_pct": number(link.get("share_pct")),
        }
    aps = {}
    for band, bssid in (entry.get("aps") or {}).items():
        if band in bands:
            aps[band] = text(bssid, 17)
    return {
        "parent": parent,
        "band": text(entry.get("band"), 4),
        "parent_band": text(entry.get("parent_band"), 4),
        "links": links,
        "aps": aps,
    }


NETWORK_KEYS = ("lan_ip", "lan_mask", "lan_proto", "wan_proto", "wan_ip",
                "dns", "ip6", "dhcp_start", "dhcp_limit", "leases",
                "portforwards")


def privileged_network(entry):
    if not isinstance(entry, dict):
        return {}
    result = {}
    for key in NETWORK_KEYS:
        value = text(entry.get(key), 64)
        if value is not None:
            result[key] = value
    return result


def privileged_network_entry(entry, bands):
    if not isinstance(entry, dict):
        raise ValueError("A network entry is not an object")
    band = text(entry.get("band"), 4)
    if band not in bands:
        return None
    return {
        "band": band,
        "role": text(entry.get("role"), 8),
        "vap": text(entry.get("vap"), 12),
        "ssid": text(entry.get("ssid"), 64),
        "key_mgmt": text(entry.get("key_mgmt"), 32),
        "wpa": text(entry.get("wpa"), 4),
        "state": text(entry.get("state"), 20),
        "enabled": entry.get("enabled") if isinstance(entry.get("enabled"), bool) else None,
    }


LED_KEYS = ("green", "red", "blue", "colorful")
LED_CONFIG_KEYS = ("enable", "mode", "night", "night_begin", "night_end")


def privileged_leds(entry):
    """Validate the collector's LED state block (absent -> None).

    The collector reads sysfs brightness per LED plus the vendor
    /etc/config/leds settings and the daemon presence. The dashboard
    renders the states and drives them through the led_set action.
    """
    if not isinstance(entry, dict):
        return None
    states_in = entry.get("states") if isinstance(entry.get("states"), dict) else {}
    states = {}
    for name in LED_KEYS:
        state = states_in.get(name)
        if not isinstance(state, dict):
            continue
        brightness = integer(state.get("brightness"), 0, 1000)
        maximum = integer(state.get("max_brightness"), 0, 1000)
        if brightness is not None or maximum is not None:
            states[name] = {"brightness": brightness,
                            "max_brightness": maximum}
    config_in = (entry.get("config")
                 if isinstance(entry.get("config"), dict) else {})
    config = {}
    for key in LED_CONFIG_KEYS:
        value = text(config_in.get(key), 16)
        if value is not None:
            config[key] = value
    daemon = entry.get("daemon")
    return {"states": states, "config": config,
            "daemon": daemon if isinstance(daemon, bool) else None}


def privileged_vpn(entry):
    """Validate the collector's WireGuard readiness block (absent -> None).

    The capability crawl (2026-12-08) found the wireguard module loaded
    with the wg tool and /dev/net/tun present but zero interfaces. The
    collector reports the readiness flags plus the raw `wg show` output
    when any interface exists.
    """
    if not isinstance(entry, dict):
        return None
    def flag(key):
        value = entry.get(key)
        return value if isinstance(value, bool) else None
    show_rc = entry.get("show_rc")
    if not (isinstance(show_rc, int) and not isinstance(show_rc, bool)
            and 0 <= show_rc <= 255):
        show_rc = None
    return {"module": flag("module"), "tun": flag("tun"), "tool": flag("tool"),
            "show": text(entry.get("show"), 400), "show_rc": show_rc}


def privileged_node(entry, known, bands):
    if not isinstance(entry, dict):
        raise ValueError("A privileged node entry is not an object")
    if entry.get("error"):
        return {"error": str(entry["error"])[:300]}
    band_entries = {}
    for name, band in (entry.get("bands") or {}).items():
        if name in bands and isinstance(band, dict):
            band_entries[name] = privileged_band(band)
    clients = [privileged_client(client, band_entries)
               for client in (entry.get("clients") or [])[:256]]
    system = entry.get("system") if isinstance(entry.get("system"), dict) else {}
    return {
        "address": text(entry.get("address"), 64),
        "model": text(entry.get("model"), 64),
        "board": text(entry.get("board"), 64),
        "firmware": text(entry.get("firmware"), 120),
        "hardware": text(entry.get("hardware"), 16),
        "uptime_s": number(entry.get("uptime_s")),
        "system": {
            "load1": number(system.get("load1")),
            "mem_total_kb": number(system.get("mem_total_kb")),
            "mem_available_kb": number(system.get("mem_available_kb")),
        },
        "bands": band_entries,
        "clients": clients,
        "backhaul": privileged_backhaul(entry.get("backhaul"), known, band_entries),
        "backhaul_policy": privileged_policy(entry.get("backhaul_policy")),
        "network": privileged_network(entry.get("network")),
        "leds": privileged_leds(entry.get("leds")),
        "vpn": privileged_vpn(entry.get("vpn")),
        "networks": [item for item in (
            privileged_network_entry(network, band_entries)
            for network in (entry.get("networks") or [])[:16]) if item],
        "pending_changes": [text(change, 120)
                            for change in (entry.get("pending_changes") or [])[:16]
                            if text(change, 120)],
    }


def privileged_data(path, snapshot):
    """Validate the privileged collector snapshot and keep known nodes."""
    if path is None or not path.exists():
        return None
    contents = json.loads(snapshot_bytes(path, PRIVILEGED_MAX_BYTES))
    if not isinstance(contents, dict) or contents.get("version") != 1:
        raise ValueError("Unsupported privileged snapshot")
    collected = number(contents.get("collected_at"))
    if collected is None:
        raise ValueError("Privileged snapshot has no collected_at")
    nodes = contents.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("Privileged snapshot has no node map")
    known = {node["name"] for node in snapshot["nodes"]}
    bands = set(BAND_KEYS)
    result = {}
    for name, entry in nodes.items():
        if name in known:
            result[name] = privileged_node(entry, known, bands)
    return {"version": 1, "collected_at": collected, "nodes": result}


def survey_profile(value):
    """Validate a {band, primary_mhz, center_mhz, width_mhz} channel profile."""
    if not isinstance(value, dict):
        return None
    band = text(value.get("band"), 8)
    if band not in BAND_KEYS:
        return None
    try:
        return {"band": band,
                "primary_mhz": integer(value.get("primary_mhz"), 2400, 7200),
                "center_mhz": integer(value.get("center_mhz"), 2400, 7200),
                "width_mhz": integer(value.get("width_mhz"), 20, 320)}
    except ValueError:
        return None


def survey_record(entry):
    if not isinstance(entry, dict):
        raise ValueError("A survey BSS record is not an object")
    band = entry.get("band")
    if band not in BAND_KEYS:
        raise ValueError("A survey BSS record has an unknown band")
    rssi = entry.get("rssi_dbm")
    return {
        "band": band,
        "ssid": text(entry.get("ssid"), 64) or "",
        "bssid": text(entry.get("bssid"), 17) or "",
        "rssi_dbm": integer(rssi, -120, None) if rssi is not None else None,
        "channel_raw": text(entry.get("channel_raw"), 24) or "",
        "security": text(entry.get("security"), 96) or "",
        "is_self": bool(entry.get("is_self")),
        "profile": survey_profile(entry.get("profile")),
    }


def survey_node(entry):
    if not isinstance(entry, dict):
        raise ValueError("A survey node entry is not an object")
    records = entry.get("bss")
    if not isinstance(records, list):
        raise ValueError("A survey node entry has no BSS list")
    live = entry.get("live") if isinstance(entry.get("live"), dict) else {}
    counts = entry.get("bss_count") if isinstance(entry.get("bss_count"), dict) else {}
    live_out = {}
    for band in BAND_KEYS:
        value = text(live.get(band), 32)
        if value:
            live_out[band] = value
    unparsed = entry.get("unparsed")
    return {
        "error": text(entry.get("error"), 200),
        "live": live_out,
        "bss_count": {band: integer(counts.get(band), 0, 10000)
                      for band in BAND_KEYS if counts.get(band) is not None},
        "unparsed": integer(unparsed, 0, 100000) if unparsed is not None else 0,
        "bss": [survey_record(record)
                for record in records[:SURVEY_MAX_BSS_PER_NODE]],
    }


def _ranked_rows(ranked, label):
    """Validate the ranked rows of a ranked report.

    Shared by the single-pass report and the multi-pass history report;
    both carry {band, primary_mhz, center_mhz, width_mhz,
    median_exposure, worst_pass_exposure} rows.
    """
    rows = ranked.get("ranked")
    if not isinstance(rows, list):
        raise ValueError("A %s report has no rows" % label)
    result = []
    for row in rows[:40]:
        if not isinstance(row, dict):
            raise ValueError("A %s row is not an object" % label)
        profile = survey_profile(row)
        median = number(row.get("median_exposure"))
        worst = number(row.get("worst_pass_exposure"))
        if profile is None or median is None or worst is None:
            continue
        result.append({**profile, "median_exposure": median,
                       "worst_pass_exposure": worst})
    return result


def survey_ranked(ranked):
    if ranked is None:
        return None
    if not isinstance(ranked, dict):
        raise ValueError("A ranked report is not an object")
    error = text(ranked.get("error"), 200)
    if error:
        return {"error": error}
    return {"ranked": _ranked_rows(ranked, "ranked")}


def survey_ranked_history(history):
    """Validate the multi-pass ranked_history report.

    The window statistics (records, window_hours, span_hours,
    node_coverage) stay next to the ranked rows: median_exposure is the
    median interference exposure across every stored survey pass in the
    window (the robust "typical" case), and worst_pass_exposure shows
    the spread a single snapshot cannot.
    """
    if history is None:
        return None
    if not isinstance(history, dict):
        raise ValueError("A ranked history report is not an object")
    error = text(history.get("error"), 200)
    if error:
        return {"error": error}
    return {
        "records": integer(history.get("records"), 0, 1000000),
        "window_hours": number(history.get("window_hours")),
        "span_hours": number(history.get("span_hours")),
        "node_coverage": text(history.get("node_coverage"), 32),
        "ranked": _ranked_rows(history, "ranked history"),
    }


def survey_data(path, snapshot):
    """Validate the site-survey snapshot and keep known nodes.

    The collector's raw `passes` stay on disk (the ranked report is derived
    from them); only display-relevant parts are published.
    """
    if path is None or not path.exists():
        return None
    contents = json.loads(snapshot_bytes(path, SURVEY_MAX_BYTES))
    if not isinstance(contents, dict) or contents.get("version") != 1:
        raise ValueError("Unsupported survey snapshot")
    collected = number(contents.get("collected_at"))
    if collected is None:
        raise ValueError("Survey snapshot has no collected_at")
    nodes = contents.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("Survey snapshot has no node map")
    known = {node["name"] for node in snapshot["nodes"]}
    result = {}
    for name, entry in nodes.items():
        if name in known:
            result[name] = survey_node(entry)
    survey = contents.get("survey")
    if not isinstance(survey, dict):
        survey = {}
    bands = survey.get("observed_bands")
    observed = [text(b, 8) for b in bands] if isinstance(bands, list) else []
    observed = [b for b in observed if b in BAND_KEYS]
    candidates = []
    for candidate in (survey.get("candidates") or [])[:40]:
        profile = survey_profile(candidate)
        if profile:
            candidates.append(profile)
    skipped = survey.get("skipped")
    counts = {}
    if isinstance(skipped, dict):
        for key, value in skipped.items():
            if isinstance(value, int) and not isinstance(value, bool):
                label = text(key, 32)
                if label:
                    counts[label] = value
    return {"version": 1, "collected_at": collected, "nodes": result,
            "observed_bands": observed, "candidates": candidates,
            "skipped": counts, "ranked": survey_ranked(contents.get("ranked")),
            "ranked_history": survey_ranked_history(
                contents.get("ranked_history"))}


def publish(source, destination, database, inventory=None, privileged=None,
            survey=None):
    payload = snapshot_bytes(source)
    if database or inventory or privileged is not None or survey is not None:
        snapshot = json.loads(payload)
        if privileged is not None:
            try:
                merged = privileged_data(privileged, snapshot)
                if merged is not None:
                    snapshot["privileged"] = merged
            except (OSError, ValueError, TypeError, KeyError) as error:
                snapshot["privileged_error"] = str(error)
        if survey is not None:
            try:
                merged = survey_data(survey, snapshot)
                if merged is not None:
                    snapshot["survey"] = merged
            except (OSError, ValueError, TypeError, KeyError) as error:
                snapshot["survey_error"] = str(error)
        try:
            snapshot["inventory"] = inventory_data(inventory, snapshot)
        except (OSError, ValueError) as error:
            snapshot["inventory_error"] = str(error)
        if database:
            snapshot["history"] = retained_history(database, snapshot)
            radio = retained_radio_history(database, snapshot)
            if radio:
                snapshot["radio_history"] = radio
        payload = json.dumps(snapshot, allow_nan=False, separators=(",", ":")).encode()
    if len(payload) > MAX_DASHBOARD_BYTES:
        raise ValueError("Dashboard payload exceeds size limit")
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            path = Path(stream.name)
            stream.write(payload)
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), 0o640)
        path.replace(destination)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


class Dashboard(BaseHTTPRequestHandler):
    def handle_one_request(self):
        self.connection.settimeout(3)
        super().handle_one_request()

    def respond(self, status, body, content_type="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.client_allowed():
            self.respond(403, b'{"error":"Source address is not permitted"}')
            return
        if not self.valid_host():
            self.respond(403, b'{"error":"Use the configured address"}')
            return
        if self.path in ("/api/status", "/api/metrics", "/api/history.csv", "/metrics"):
            if self.server.export_only and self.path in ("/api/status", "/api/history.csv"):
                self.respond(404, b'{"error":"Unknown path"}')
                return
            try:
                data = snapshot_bytes(self.server.snapshot, MAX_DASHBOARD_BYTES)
                if self.path == "/api/metrics":
                    data = json.dumps(metrics_snapshot(data), allow_nan=False).encode()
                elif self.path == "/metrics":
                    data = prometheus(metrics_snapshot(data))
                elif self.path == "/api/history.csv":
                    data = history_csv(data)
            except (OSError, ValueError, KeyError, TypeError):
                self.respond(503, b'{"error":"A collector snapshot is unavailable"}')
            else:
                if self.path == "/api/history.csv":
                    self.respond(200, data, "text/csv; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="deco-history.csv"'})
                    return
                content_type = "text/plain; version=0.0.4; charset=utf-8" if self.path == "/metrics" else "application/json"
                self.respond(200, data, content_type)
            return
        if self.server.export_only:
            self.respond(404, b'{"error":"Unknown path"}')
            return
        if self.path == "/api/plan" or self.path.startswith(("/api/plan/image/", "/api/plan/background/")):
            self.serve_plan()
            return
        if self.path not in ASSET_ROUTES:
            self.respond(404, b'{"error":"Unknown path"}')
            return
        file_name, content_type = ASSET_ROUTES[self.path]
        self.respond(200, (ASSETS / file_name).read_bytes(), content_type)

    def serve_plan(self):
        editor = deco_plan.editor_directory(self.server.plan_state)
        try:
            with self.server.plan_lock:
                plan = deco_plan.editable_plan(self.server.floors, editor)
                if self.path.startswith("/api/plan/background/"):
                    floor = self.background_floor(plan)
                    filename = deco_plan.background_path(editor, floor["id"]).name
                    path = deco_plan.contained_image_path(editor, filename)
                    with path.open("rb") as stream:
                        data = stream.read(deco_plan.MAX_IMAGE_BYTES + 1)
                    content_type = deco_plan.background_type(data)
                    if not content_type or len(data) > deco_plan.MAX_IMAGE_BYTES:
                        raise deco_plan.PlanError("Unknown image")
                elif self.path == "/api/plan":
                    placement = deco_plan.load_placement(self.server.plan_state, plan)
        except (OSError, ValueError) as exc:
            if self.path.startswith("/api/plan/background/"):
                self.respond(404, b'{"error":"Unknown image"}')
                return
            message = str(exc) if isinstance(exc, deco_plan.PlanError) else "Could not read the floor plan editor"
            self.respond(200, json.dumps({"plan": None, "error": message}).encode())
            return
        if self.path.startswith("/api/plan/background/"):
            self.respond(200, data, content_type)
            return
        if self.path.startswith("/api/plan/image/"):
            found = deco_plan.image_file(self.server.floors, plan, self.path[len("/api/plan/image/"):])
            if not found:
                self.respond(404, b'{"error":"Unknown image"}')
                return
            path, content_type = found
            # SVG plans are images only: no scripts, even when opened directly.
            try:
                with path.open("rb") as stream:
                    data = stream.read(deco_plan.MAX_IMAGE_BYTES + 1)
                if len(data) > deco_plan.MAX_IMAGE_BYTES:
                    raise ValueError("Image exceeds size limit")
            except (OSError, ValueError):
                self.respond(404, b'{"error":"Unknown image"}')
                return
            self.respond(200, data, content_type,
                         headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})
            return
        self.respond(200, json.dumps({"plan": plan, "placement": placement}).encode())

    def background_floor(self, plan):
        floor_id = self.path[len("/api/plan/background/"):]
        for floor in (plan or {}).get("floors", []):
            if floor["id"] == floor_id:
                return floor
        raise deco_plan.PlanError("Choose an existing floor")

    def plan_body(self, limit, types):
        length = int(self.headers.get("Content-Length", "0"))
        if (len(self.headers.get_all("Content-Length") or []) != 1 or not 0 < length <= limit
                or self.headers.get_content_type() not in types):
            raise deco_plan.PlanError("Invalid request type or size")
        body = self.rfile.read(length)
        if len(body) != length:
            raise deco_plan.PlanError("Incomplete request")
        return body

    def save_plan(self):
        editor = deco_plan.editor_directory(self.server.plan_state)
        try:
            raw = json.loads(self.plan_body(deco_plan.MAX_PLACEMENT_BYTES, {"application/json"}))
            with self.server.plan_lock:
                plan = deco_plan.editable_plan(self.server.floors, editor)
                if not plan:
                    raise deco_plan.PlanError("No floor plans are configured")
                placement = deco_plan.validate_placement(raw, plan)
                deco_plan.save_placement(self.server.plan_state, placement)
        except (ValueError, TypeError, RecursionError) as exc:
            message = str(exc) if isinstance(exc, deco_plan.PlanError) else "Invalid placement request"
            self.respond(400, json.dumps({"error": message}).encode())
            return
        except OSError:
            self.respond(503, b'{"error":"The placement could not be saved on the server"}')
            return
        self.respond(200, json.dumps({"ok": True, "placement": placement}).encode())

    def edit_plan(self):
        editor = deco_plan.editor_directory(self.server.plan_state)
        try:
            if self.path == "/api/plan/layout":
                edit = json.loads(self.plan_body(4096, {"application/json"}))
                with self.server.plan_lock:
                    plan = deco_plan.change_layout(self.server.floors, editor, edit)
            else:
                data = self.plan_body(deco_plan.MAX_IMAGE_BYTES, {"image/png", "image/jpeg"})
                with self.server.plan_lock:
                    plan = deco_plan.editable_plan(self.server.floors, editor)
                    floor = self.background_floor(plan)
                    deco_plan.save_background(editor, floor["id"], self.headers.get_content_type(), data)
                    floor["background"] = True
        except (ValueError, RecursionError) as exc:
            message = str(exc) if isinstance(exc, deco_plan.PlanError) else "Invalid floor plan edit"
            self.respond(400, json.dumps({"error": message}).encode())
            return
        except OSError:
            self.respond(503, b'{"error":"The floor plan could not be saved on the server"}')
            return
        self.respond(200, json.dumps({"ok": True, "plan": plan}).encode())

    def same_origin(self):
        return self.headers.get_all("Origin") == ["http://" + self.headers["Host"]]

    def do_POST(self):
        if not self.client_allowed() or not self.valid_host() or not self.same_origin():
            self.respond(403, b'{"error":"Unexpected origin"}')
            return
        if self.server.export_only:
            self.respond(404, b'{"error":"Unknown path"}')
            return
        if self.path == "/api/plan/placement":
            self.save_plan()
        elif self.path == "/api/plan/layout" or self.path.startswith("/api/plan/background/"):
            self.edit_plan()
        else:
            self.respond(404, b'{"error":"Unknown path"}')

    def log_message(self, *_):
        pass

    def valid_host(self):
        values = self.headers.get_all("Host") or []
        return len(values) == 1 and values[0] in self.server.host_headers

    def client_allowed(self):
        return self.client_address[0] in self.server.allowed


class SignInDashboard(Dashboard):
    def client_allowed(self):
        return IPv4Address(self.client_address[0]) in self.server.allowed

    def cookies(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        session = cookie.get("deco_session")
        return session.value if session else ""

    def signed_in(self):
        return self.server.sessions.get(self.cookies(), 0) > time.monotonic()

    def redirect(self, destination, cookie=None):
        headers = {"Location": destination}
        if cookie is not None:
            headers["Set-Cookie"] = cookie
        self.respond(303, b"", headers=headers)

    def sign_in_form(self, failed=False):
        payload = (ASSETS / "login.html").read_bytes()
        if failed:
            payload = payload.replace(b"hidden id=\"login-error\"", b"id=\"login-error\"")
        self.respond(401 if failed else 200, payload, "text/html; charset=utf-8",
                     headers={"X-Frame-Options": "DENY"})

    def do_GET(self):
        if not self.client_allowed() or not self.valid_host():
            self.respond(403, b'{"error":"Use the configured address"}')
            return
        if self.path == "/login":
            if self.signed_in():
                self.redirect("/")
            else:
                self.sign_in_form()
            return
        if self.path in PUBLIC_ASSETS:
            super().do_GET()
            return
        if not self.signed_in():
            if self.path == "/":
                self.redirect("/login")
            else:
                self.respond(401, b'{"error":"Sign in required"}')
            return
        if self.path == "/session":
            self.respond(200, b'{"sign_out":true}')
            return
        if self.path == "/api/actions":
            with self.server.action_lock:
                actions = list(self.server.actions)
            self.respond(200, json.dumps({"actions": actions}).encode())
            return
        super().do_GET()

    def forward_control(self, request):
        payload = json.dumps(request).encode() + b"\n"
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(CONTROL_TIMEOUT)
        try:
            connection.connect(str(self.server.control_socket))
            connection.sendall(payload)
            reply = b""
            while not reply.endswith(b"\n"):
                chunk = connection.recv(4096)
                if not chunk:
                    break
                reply += chunk
        finally:
            connection.close()
        if not reply.strip():
            raise ValueError("the control service returned nothing")
        return json.loads(reply.decode("utf-8"))

    def run_action(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (not 0 < length <= MAX_ACTION_BYTES
                    or self.headers.get_content_type() != "application/json"):
                raise ValueError("Invalid action request")
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("Invalid action request")
        except (UnicodeError, ValueError):
            self.respond(400, b'{"error":"Invalid action request"}')
            return
        if request.get("action") not in ACTION_NAMES:
            self.respond(400, b'{"error":"Unknown action"}')
            return
        if request.get("confirm") is not True:
            self.respond(400, b'{"error":"Confirmation required"}')
            return
        entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "action": request["action"], "node": str(request.get("node"))}
        try:
            response = self.forward_control(request)
        except (OSError, ValueError) as exc:
            response = {"ok": False,
                        "error": "The control service is unavailable: %s" % exc}
        entry["ok"] = bool(response.get("ok"))
        # VPN results can contain private keys, PSKs and client profiles.
        if request["action"] not in {"wg_server", "openvpn"}:
            entry["detail"] = response.get("result") or response.get("error")
        with self.server.action_lock:
            self.server.actions.appendleft(entry)
        self.respond(200 if entry["ok"] else 502, json.dumps(response).encode())

    def do_POST(self):
        if not self.client_allowed() or not self.valid_host() or not self.same_origin():
            self.respond(403, b'{"error":"Unexpected origin"}')
            return
        if self.path in ("/api/plan/placement", "/api/plan/layout") or self.path.startswith("/api/plan/background/"):
            if not self.signed_in():
                self.respond(401, b'{"error":"Sign in required"}')
                return
            super().do_POST()
            return
        if self.path == "/logout":
            self.server.sessions.pop(self.cookies(), None)
            self.redirect("/login", "deco_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")
            return
        if self.path == "/api/action":
            if not self.signed_in():
                self.respond(401, b'{"error":"Sign in required"}')
                return
            self.run_action()
            return
        if self.path != "/login":
            self.respond(404, b'{"error":"Unknown path"}')
            return
        now = time.monotonic()
        address = self.client_address[0]
        blocked = self.server.failures
        for key in list(blocked):
            if blocked[key][1] < now:
                blocked.pop(key)
        attempts, until = blocked.get(address, (0, now + 60))
        if attempts >= 5 or (address not in blocked and len(blocked) >= 128):
            self.respond(429, b'{"error":"Too many sign-in attempts. Try again in a minute."}',
                         headers={"Retry-After": str(max(1, int(until - now)))})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError("Invalid form")
            fields = parse_qs(self.rfile.read(length).decode(), max_num_fields=4)
            password = fields.get("password", [""])[0]
        except (UnicodeError, ValueError):
            self.respond(400, b'{"error":"Invalid sign-in form"}')
            return
        credential = self.server.credential
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), credential["salt"], PASSWORD_ITERATIONS)
        if not hmac.compare_digest(actual, credential["digest"]):
            blocked[address] = (attempts + 1, until)
            self.sign_in_form(failed=True)
            return
        blocked.pop(address, None)
        active = self.server.sessions
        for token in list(active):
            if active[token] < now:
                active.pop(token)
        while len(active) >= 32:
            active.pop(next(iter(active)))
        token = secrets.token_urlsafe(32)
        active[token] = now + SESSION_SECONDS
        self.redirect("/", f"deco_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    server = actions.add_parser("serve")
    server.add_argument("snapshot", type=Path)
    server.add_argument("--port", type=int, default=8766)
    server.add_argument("--floors", type=Path, default=FLOORS_DIR)
    server.add_argument("--plan-state", type=Path, default=PLAN_STATE)
    exporter = actions.add_parser("export")
    exporter.add_argument("snapshot", type=Path)
    exporter.add_argument("--bind", required=True, type=IPv4Address)
    exporter.add_argument("--allow", required=True, type=IPv4Address, action="append")
    exporter.add_argument("--port", type=int, default=8767)
    lan = actions.add_parser("lan")
    lan.add_argument("snapshot", type=Path)
    lan.add_argument("--bind", required=True, type=IPv4Address)
    lan.add_argument("--allow-network", required=True, type=IPv4Network)
    lan.add_argument("--name", action="append", default=[])
    lan.add_argument("--credentials", required=True, type=Path)
    lan.add_argument("--port", type=int, default=8766)
    lan.add_argument("--control-socket", type=Path, default=CONTROL_SOCKET)
    lan.add_argument("--floors", type=Path, default=FLOORS_DIR)
    lan.add_argument("--plan-state", type=Path, default=PLAN_STATE)
    publisher = actions.add_parser("publish")
    publisher.add_argument("source", type=Path)
    publisher.add_argument("destination", type=Path)
    publisher.add_argument("--history-db", type=Path)
    publisher.add_argument("--inventory", type=Path)
    publisher.add_argument("--privileged", type=Path)
    publisher.add_argument("--survey", type=Path)
    args = parser.parse_args()
    if args.action == "publish":
        publish(args.source, args.destination, args.history_db, args.inventory,
                args.privileged, args.survey)
        return
    export_only = args.action == "export"
    auth = args.action == "lan"
    address = str(args.bind) if export_only or auth else "127.0.0.1"
    if (export_only or auth) and (args.bind.is_unspecified or args.bind.is_multicast):
        parser.error("Bind the service to a concrete collector address")
    if auth:
        data = json.loads(args.credentials.read_bytes())
        credential = {key: bytes.fromhex(data[key]) for key in ("salt", "digest")}
        if len(credential["salt"]) != 32 or len(credential["digest"]) != 32:
            parser.error("Invalid dashboard credential")
    handler = SignInDashboard if auth else Dashboard
    server_class = ThreadingHTTPServer if auth else HTTPServer
    with server_class((address, args.port), handler) as http:
        http.snapshot = args.snapshot
        http.allowed = {str(source) for source in args.allow} if export_only else (
            args.allow_network if auth else {"127.0.0.1"}
        )
        http.export_only = export_only
        http.floors = getattr(args, "floors", FLOORS_DIR)
        http.plan_state = getattr(args, "plan_state", PLAN_STATE)
        http.plan_lock = threading.Lock()
        http.host_headers = {f"{host}:{http.server_port}" for host in ([address, *args.name] if auth else [address])}
        if auth:
            http.credential = credential
            http.sessions = {}
            http.failures = {}
            http.control_socket = args.control_socket
            http.actions = deque(maxlen=ACTION_LOG)
            http.action_lock = threading.Lock()
        http.serve_forever()


if __name__ == "__main__":
    main()
