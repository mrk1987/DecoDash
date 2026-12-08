"""Collect an unauthenticated reachability snapshot of a stock Deco network."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from deco_probe import probe


@dataclass(frozen=True)
class Node:
    name: str
    address: str
    check: str
    source: str | None = None


def ipv4(value):
    if not isinstance(value, str):
        raise ValueError("Use an IPv4 address string")
    address = IPv4Address(value)
    if address.is_unspecified or address.is_multicast or int(address) == 0xFFFFFFFF:
        raise ValueError(f"Expected a unicast IPv4 address, got {address}")
    return str(address)


def load_nodes(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or set(document) != {"nodes"}:
        raise ValueError("Configuration must be an object with a nodes array")
    entries = document["nodes"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 16:
        raise ValueError("Configure between 1 and 16 nodes")
    nodes = []
    for entry in entries:
        if not isinstance(entry, dict) or not (
            {"name", "address", "check"} <= entry.keys()
            <= {"name", "address", "check", "source"}
        ):
            raise ValueError("Each node needs name, address and check, with optional source")
        name, check = entry["name"], entry["check"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", name):
            raise ValueError("Node names must be 1–40 letters, digits, underscores or hyphens")
        if check not in ("http", "icmp"):
            raise ValueError("Node check must be http or icmp")
        nodes.append(Node(
            name, ipv4(entry["address"]), check,
            ipv4(entry["source"]) if "source" in entry else None,
        ))
    if len({node.name.casefold() for node in nodes}) != len(nodes):
        raise ValueError("Node names must be unique")
    if len({node.address for node in nodes}) != len(nodes):
        raise ValueError("Node addresses must be unique")
    return nodes


def ping(node):
    windows = sys.platform == "win32"
    if windows:
        command = ["ping.exe", "-4", "-n", "1", "-w", "2000"]
        source_flag = "-S"
    else:
        command = ["ping", "-4", "-n", "-c", "1", "-W", "2"]
        source_flag = "-I"
    if node.source:
        command.extend([source_flag, node.source])
    command.append(node.address)
    try:
        result = subprocess.run(command, capture_output=True, timeout=5, check=False)
    except subprocess.TimeoutExpired:
        return "PingTimeout"
    except OSError as exc:
        return type(exc).__name__
    # Windows can return zero for an ICMP unreachable message from a gateway.
    if windows and result.returncode == 0 and b"TTL=" not in result.stdout.upper():
        return "NoEchoReply"
    if result.returncode != 0:
        return "NoEchoReply" if result.returncode == 1 else "PingFailed"
    return None


def check_node(node):
    result = {"name": node.name, "address": node.address, "check": node.check}
    if node.check == "http":
        _, tcp_ms, http_ms, status, error = probe(node.address, node.source)
        if error is None and not (status is not None and 200 <= status < 400):
            error = "UnexpectedHTTPStatus"
        result.update(tcp_ms=tcp_ms, http_ms=http_ms, status=status)
    else:
        error = ping(node)
    return {**result, "up": error is None, "error": error}


def collect(nodes):
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        results = list(pool.map(check_node, nodes))
    return {"version": 1, "collected_at": time.time(), "nodes": results}


def write_snapshot(path, payload):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--output", type=Path, help="replace this snapshot atomically")
    parser.add_argument("--require-up", action="store_true",
                        help="exit 2 if at least one configured check fails")
    args = parser.parse_args()
    try:
        nodes = load_nodes(args.config)
        snapshot = collect(nodes)
        payload = json.dumps(snapshot, allow_nan=False) + "\n"
        if args.output:
            write_snapshot(args.output, payload)
        else:
            sys.stdout.write(payload)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    return 2 if args.require_up and any(not row["up"] for row in snapshot["nodes"]) else 0


if __name__ == "__main__":
    sys.exit(main())
