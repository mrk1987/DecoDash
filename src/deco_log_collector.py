#!/usr/bin/env python3
"""DecoDash log collector — receives the syslog push from Deco nodes.

The stock Deco firmware can stream its log ring to a remote server:
`uci set system.system.log_ip=<this box>` (plus log_port/log_proto) makes
the stock init run `logread -f -r <ip> <port> -u -h hostname(MAC)`, which
sends one UDP datagram per message as `<PRI>hostname message` — no
timestamp on the wire (the device build predates it; arrival time is
recorded instead). The full spec and the measured gotchas are recorded in the
project's reverse-engineering notes.

Records land as one JSON line per message in a per-source file under
DECO_LOG_DIR (default /var/lib/deco-log), capped per file and pruned by
age. The dashboard reads the same store through the control service
(log_feed action); this collector never touches the network beyond the
listener socket.
"""
from collections import deque
from ipaddress import IPv4Address
import json
import os
import re
import socket
import sys
import time

LOG_DIR = os.environ.get("DECO_LOG_DIR", "/var/lib/deco-log")
PORT = int(os.environ.get("DECO_LOG_PORT", "514"))
MAX_LINES_PER_SOURCE = 2000
MAX_AGE_SECONDS = 7 * 24 * 3600
VIEW_GROUP = "deco-monitor-view"
PRUNE_INTERVAL = 300

PRI_RE = re.compile(r"^<(\d{1,3})>(.*)$", re.DOTALL)
# hostname(MAC) — the vendor MAC format is dashed uppercase
# (AA-BB-CC-DD-EE-FF, measured 2026-12-08); colons/dots accepted too.
HOST_RE = re.compile(r"^(.+?\([0-9a-fA-F:.-]{6,20}\)) (.*)$", re.DOTALL)
LEVEL_NAMES = ("emerg", "alert", "crit", "err", "warn",
               "notice", "info", "debug")


def parse_datagram(data, source_ip):
    """One UDP datagram -> record dict (arrival time; msg as sent)."""
    record = {"ts": round(time.time(), 3), "src": source_ip, "host": None,
              "pri": None, "facility": None, "level": None,
              "level_name": None, "msg": ""}
    text = data.decode("utf-8", "replace")
    match = PRI_RE.match(text)
    if match:
        record["pri"] = int(match.group(1))
        record["facility"] = record["pri"] >> 3
        record["level"] = record["pri"] & 7
        if record["level"] < len(LEVEL_NAMES):
            record["level_name"] = LEVEL_NAMES[record["level"]]
        rest = match.group(2)
        host_match = HOST_RE.match(rest)
        if host_match:
            record["host"] = host_match.group(1)
            rest = host_match.group(2)
        record["msg"] = rest
    else:
        record["msg"] = text
    return record


def safe_name(source_ip):
    return re.sub(r"[^0-9a-fA-F:.]", "_", source_ip)


def append_record(record, counts):
    path = os.path.join(LOG_DIR, safe_name(record["src"]) + ".jsonl")
    fresh = not os.path.exists(path)
    if path not in counts:
        if fresh:
            counts[path] = 0
        else:
            with open(path, encoding="utf-8") as handle:
                counts[path] = sum(1 for _ in handle)
    line = json.dumps(record, ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    if fresh:
        # readable by the dashboard's group for manual inspection; the
        # control service (root) is the actual reader.
        try:
            import grp  # Unix only; kept out of the module import so the
                        # parser stays testable on any platform
            os.chown(path, 0, grp.getgrnam(VIEW_GROUP).gr_gid)
            os.chmod(path, 0o640)
        except (KeyError, OSError, AttributeError, ImportError):
            pass
    count = counts[path] + 1
    if count >= MAX_LINES_PER_SOURCE:
        with open(path, encoding="utf-8") as handle:
            keep = deque(handle, maxlen=MAX_LINES_PER_SOURCE // 2)
        with open(path, "w", encoding="utf-8") as handle:
            handle.writelines(keep)
        count = len(keep)
    counts[path] = count


def prune_old(counts):
    cutoff = time.time() - MAX_AGE_SECONDS
    try:
        names = os.listdir(LOG_DIR)
    except OSError:
        return
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        path = os.path.join(LOG_DIR, name)
        try:
            if os.stat(path).st_mtime < cutoff:
                os.unlink(path)
                counts.pop(path, None)
        except OSError:
            continue


def listen_address():
    address = IPv4Address(os.environ.get("DECO_LOG_BIND")
                          or os.environ.get("DECO_DASHBOARD_BIND") or "127.0.0.1")
    if address.is_unspecified or address.is_multicast or int(address) == 0xFFFFFFFF:
        raise ValueError("Syslog needs a specific unicast IPv4 address")
    return str(address)


def main():
    try:
        address = listen_address()
    except ValueError as exc:
        sys.exit(f"Invalid syslog listen address: {exc}")
    os.makedirs(LOG_DIR, exist_ok=True)
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((address, PORT))
    listener.settimeout(5)
    print(f"deco-log-collector listening on {address}:{PORT}/udp -> {LOG_DIR}",
          flush=True)
    counts = {}
    next_prune = time.time() + PRUNE_INTERVAL
    while True:
        try:
            data, addr = listener.recvfrom(65536)
        except socket.timeout:
            data = None
        if data:
            append_record(parse_datagram(data, addr[0]), counts)
        if time.time() >= next_prune:
            prune_old(counts)
            next_prune = time.time() + PRUNE_INTERVAL


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
