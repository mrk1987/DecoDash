"""Live control of the bench TEST unit through the verified root channel.

The cockpit reads the stock radio state here and runs one guarded radio trial
on any band: save the current UCI values, apply the requested channel, width
and power, verify the live driver chanspec, hold, and restore the saved values
unless the operator keeps it. The device's own `wl chanspecs` list decides
which channel and width combinations are offered. Trials survive a cockpit
restart through the SQLite journal; an unfinished trial is restored on the
next start.

The transport is injectable so the transaction is testable without a device.

Usage:
  python tools/deco_device.py status
  python tools/deco_device.py trial 5 36 80 high --hold 60 [--keep]
"""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import uuid

EXPECTED_TARGET = "model_bcm_bcm675x/generic"
TRIAL_WIDTHS = (20, 40, 80, 160)
TRIAL_POWERS = ("low", "middle", "high")
DEFAULT_HOLD_SECONDS = 60
STATUS_MAX_AGE = 8.0
WIRELESS_KEYS = ("channel", "htmode", "txpower")
# UCI knobs the Deco app never exposes (docs/device-capability-crawl.md,
# 2026-12-08): per-radio isolation, OFDMA, TxBF, DBDC, beacon interval and
# the 5 GHz DFS block list. Read by STATUS_SCRIPT, applied by the control
# service's radio_knobs action, shown in the DecoDash manual-radio panel.
RADIO_KNOBS = ("isolate", "ofdma_on", "txbf_on", "dbdc_enable",
               "beacon_int", "blockdfslist")
ACTIVE_STATES = ("applying", "holding", "restoring")
RECOVERABLE_STATES = ("applying", "holding", "restoring", "interrupted",
                      "recovery_failed", "restore_failed")
RECOVERY_STALE_SECONDS = 45
CONSOLE_LOCK = "/tmp/deco-radio24.lock"

BANDS = {
    "2.4": {"dev": "wifi0", "vap": "wl22", "bh": "wl2"},
    "5": {"dev": "wifi1", "vap": "wl02", "bh": "wl0"},
    "6": {"dev": "wifi3", "vap": "wl11", "bh": "wl1"},
}

CHANSPEC_RE = re.compile(
    r"^\s*(?:6g)?(?P<channel>\d+)(?P<side>[ul])?(?:/(?P<width>\d+))?"
    r"\s+\(0x(?P<hex>[0-9a-fA-F]+)\)\s*$"
)
CHANSPEC_TOKEN_RE = re.compile(
    r"(?:6g)?(?P<channel>\d+)(?P<side>[ul])?(?:/(?P<width>\d+))?"
    r"\s+\(0x[0-9a-fA-F]+\)"
)

STATUS_SCRIPT = r"""
echo "META|target|$(grep -F DISTRIB_TARGET /etc/openwrt_release 2>/dev/null | cut -d= -f2 | tr -d "'")"
echo "META|release|$(grep -F DISTRIB_DESCRIPTION /etc/openwrt_release 2>/dev/null | cut -d= -f2 | tr -d "'")"
echo "META|model|$(cat /tmp/sysinfo/model 2>/dev/null)"
echo "META|console_lock|$([ -d /tmp/deco-radio24.lock ] && echo present || echo absent)"
for band in "2.4 wifi0 wl22 wl2" "5 wifi1 wl02 wl0" "6 wifi3 wl11 wl1"; do
  set -- $band
  echo "BAND|$1|$2|$3"
  echo "UCI|$1|channel|$(timeout -t 3 uci -q get wireless.$2.channel 2>/dev/null)"
  echo "UCI|$1|htmode|$(timeout -t 3 uci -q get wireless.$2.htmode 2>/dev/null)"
  echo "UCI|$1|txpower|$(timeout -t 3 uci -q get wireless.$2.txpower 2>/dev/null)"
  echo "UCI|$1|country|$(timeout -t 3 uci -q get wireless.$2.country 2>/dev/null)"
  for knob in isolate ofdma_on txbf_on dbdc_enable beacon_int blockdfslist; do
    echo "UCI|$1|$knob|$(timeout -t 3 uci -q get wireless.$2.$knob 2>/dev/null)"
  done
  echo "LIVE|$1|chanspec|$(timeout -t 3 wl -i $3 chanspec 2>/dev/null)"
  echo "LIVE|$1|chanspecs|$(timeout -t 5 wl -i $3 chanspecs 2>/dev/null | tr '\n' ',')"
  echo "LIVE|$1|txpwr|$(timeout -t 3 wl -i $3 txpwr 2>/dev/null)"
  echo "LIVE|$1|noise|$(timeout -t 3 wl -i $3 noise 2>/dev/null)"
  echo "LIVE|$1|chanim|$(timeout -t 5 wl -i $3 chanim_stats 2>/dev/null | tr '\n' ';')"
  echo "LIVE|$1|clients|$(timeout -t 3 wl -i $3 assoclist 2>/dev/null | grep -c ':')"
  echo "LIVE|$1|bh_bssid|$(timeout -t 3 wl -i $4 status 2>/dev/null | sed -n 's/^BSSID: \([^[:space:]]*\).*/\1/p' | head -1)"
done
pending=$(timeout -t 3 uci changes wireless 2>/dev/null); rc=$?
echo "PENDING|$rc|$(printf '%s' "$pending" | tr '\n' ';')"
echo "UPTIME|$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
"""

CLIENTS_SCRIPT = r"""
for band in "2.4 wl22 81" "5 wl02 115" "6 wl11 131"; do
  set -- $band
  echo "BAND|$1|$2|$3"
  echo "AP|$1|$2|$(hostapd_cli -i $2 get_config 2>/dev/null | sed -n 's/^bssid=//p' | head -1)|$(hostapd_cli -i $2 status 2>/dev/null | sed -n 's/^freq=//p' | head -1)"
  for mac in $(timeout -t 3 wl -i $2 assoclist 2>/dev/null | sed -n 's/^assoclist //p'); do
    echo "MAC|$1|$mac"
    echo "RSSI|$1|$mac|$(timeout -t 3 wl -i $2 rssi $mac 2>/dev/null)"
    timeout -t 3 wl -i $2 sta_info $mac 2>/dev/null | sed -n "s/^[[:space:]]*chanspec /CHAN|$1|$mac|/p; s/^[[:space:]]*rate of last tx pkt: /RATE|$1|$mac|/p; s/^[[:space:]]*in network /ONLINE|$1|$mac|/p; s/^[[:space:]]*tx total bytes: /TXBYTES|$1|$mac|/p; s/^[[:space:]]*rx data bytes: /RXBYTES|$1|$mac|/p"
  done
done
echo "ARP|$(cat /proc/net/arp 2>/dev/null | awk 'NR>1 {print $1","$4}')"
"""


class DeviceError(RuntimeError):
    """A device operation failed or a reading could not be trusted."""


class DeviceUnavailable(DeviceError):
    """The root channel could not be opened."""


class DeviceBusy(DeviceError):
    """Another bench trial is already running."""


def chanspec_channel(chanspec):
    """Return the primary channel printed by `wl chanspec`, or None."""
    match = CHANSPEC_RE.match(chanspec or "")
    return int(match.group("channel")) if match else None


def chanspec_width(chanspec):
    """Return the width in MHz from a printed chanspec, or None."""
    match = CHANSPEC_RE.match(chanspec or "")
    if not match:
        return None
    if match.group("width"):
        return int(match.group("width"))
    return 40 if match.group("side") else 20


def parse_chanspecs(text):
    """Return every valid (channel, width) pair in a `wl chanspecs` dump."""
    pairs = set()
    for match in CHANSPEC_TOKEN_RE.finditer(text or ""):
        channel = int(match.group("channel"))
        if match.group("width"):
            width = int(match.group("width"))
        elif match.group("side"):
            width = 40
        else:
            width = 20
        pairs.add((channel, width))
    return sorted(pairs)


def parse_chanim(text):
    """Read the counters from one `wl chanim_stats` dump, or None."""
    names = None
    values = None
    result = {}
    for part in (text or "").split(";"):
        line = part.strip()
        if line.startswith("chanspec "):
            names = line.split()
        elif line.startswith("0x"):
            tokens = line.split()
            if names and len(tokens) == len(names):
                values = tokens
        elif line.lower().startswith("chan_util:"):
            try:
                result["chan_util"] = int(line.split(":", 1)[1])
            except ValueError:
                pass
    if names and values:
        for name, value in zip(names, values):
            if name == "chanspec":
                result["chanspec"] = value
            else:
                try:
                    result[name] = int(value)
                except ValueError:
                    pass
    return result or None


def chanspec_matches(chanspec, channel, width):
    """Require the printed primary channel and width to match the request."""
    return (chanspec_channel(chanspec) == channel
            and chanspec_width(chanspec) == width)


def width_htmode(width):
    if width not in TRIAL_WIDTHS:
        raise DeviceError(f"Unsupported width {width}.")
    return f"HT{width}"


def htmode_width(htmode):
    match = re.match(r"^[A-Z]+(\d+)$", htmode or "")
    return int(match.group(1)) if match else None


def _integer(value):
    match = re.match(r"^\s*(-?\d+)", value or "")
    return int(match.group(1)) if match else None


def _row_value(row, name):
    """Read an optional journal column, tolerating an unmigrated table."""
    return row[name] if name in row.keys() else None


def parse_status(text, now=None):
    """Turn the STATUS_SCRIPT output into a band map; pure for testing."""
    status = {
        "read_at": time.time() if now is None else now,
        "target": None,
        "release": None,
        "model": None,
        "console_lock": False,
        "uptime_s": None,
        "pending_changes": [],
        "pending_known": False,
        "bands": {},
    }
    for line in text.splitlines():
        parts = line.strip().split("|")
        kind = parts[0]
        if kind == "META" and len(parts) >= 3:
            if parts[1] == "console_lock":
                status["console_lock"] = parts[2] == "present"
            elif parts[1] in ("target", "release", "model"):
                status[parts[1]] = parts[2]
        elif kind == "BAND" and len(parts) >= 4:
            status["bands"][parts[1]] = {
                "dev": parts[2], "vap": parts[3], "uci": {}, "live": {},
            }
        elif kind in ("UCI", "LIVE") and len(parts) >= 4:
            band = status["bands"].setdefault(
                parts[1], {"dev": None, "vap": None, "uci": {}, "live": {}},
            )
            band["uci" if kind == "UCI" else "live"][parts[2]] = parts[3]
        elif kind == "PENDING":
            fields = parts[1:]
            if fields and fields[0].isdigit():
                status["pending_known"] = fields[0] == "0"
                fields = fields[1:]
            else:
                status["pending_known"] = True  # fixture without a status code
            status["pending_changes"] = [
                change.strip() for change in "|".join(fields).split(";")
                if change.strip()
            ]
        elif kind == "UPTIME" and len(parts) > 1:
            try:
                status["uptime_s"] = float(parts[1])
            except ValueError:
                pass
    for name, band in status["bands"].items():
        live = band["live"]
        live["chanspec"] = (live.get("chanspec") or "").strip()
        live["channel"] = chanspec_channel(live["chanspec"])
        live["width"] = chanspec_width(live["chanspec"])
        live["noise_dbm"] = _integer(live.get("noise"))
        live["clients"] = _integer(live.get("clients"))
        live["chanim"] = parse_chanim(live.get("chanim"))
        supported = parse_chanspecs(live.get("chanspecs"))
        live["supported"] = [[channel, width] for channel, width in supported]
        live["channels"] = sorted({channel for channel, _ in supported})
        live["widths"] = sorted({width for _, width in supported})
        if name == "5":
            live["dfs_channels"] = [
                channel for channel in live["channels"] if 52 <= channel <= 144
            ]
        bssid = (live.get("bh_bssid") or "").strip()
        live["bh_bssid"] = bssid
        live["bh_up"] = bool(bssid) and bssid != "00:00:00:00:00:00"
    return status


def freq_to_channel(freq, band):
    """Convert a reported centre frequency to the channel number."""
    try:
        freq = int(freq)
    except (TypeError, ValueError):
        return None
    if band == "2.4":
        return round((freq - 2407) / 5)
    if band == "5":
        return (freq - 5000) // 5
    return (freq - 5950) // 5


def parse_clients(text):
    """Parse CLIENTS_SCRIPT output into bands and associated clients."""
    bands = {}
    clients = {}
    arp = {}
    for raw in text.splitlines():
        parts = raw.strip().split("|")
        if not parts or not parts[0]:
            continue
        kind = parts[0]
        if kind == "BAND" and len(parts) >= 4:
            bands[parts[1]] = {
                "band": parts[1], "vap": parts[2],
                "opclass": _integer(parts[3]), "bssid": None,
                "freq": None, "channel": None,
            }
        elif kind == "AP" and len(parts) >= 5:
            entry = bands.setdefault(parts[1], {"band": parts[1], "vap": parts[2]})
            entry["bssid"] = parts[3] or None
            entry["freq"] = _integer(parts[4])
        elif kind == "MAC" and len(parts) >= 3:
            mac = parts[2].strip().upper()
            clients[(parts[1], mac)] = {
                "band": parts[1], "mac": mac, "ip": None, "rssi": None,
                "chanspec": None, "rate": None, "online_s": None,
                "tx_bytes": None, "rx_bytes": None, "vap": None,
            }
        elif kind in ("RSSI", "CHAN", "RATE", "ONLINE", "TXBYTES", "RXBYTES") and len(parts) >= 4:
            client = clients.get((parts[1], parts[2].strip().upper()))
            if client is None:
                continue
            key = {"RSSI": "rssi", "CHAN": "chanspec", "RATE": "rate",
                   "ONLINE": "online_s", "TXBYTES": "tx_bytes",
                   "RXBYTES": "rx_bytes"}[kind]
            value = parts[3].strip()
            if kind in ("RSSI", "ONLINE", "TXBYTES", "RXBYTES"):
                client[key] = _integer(value)
            else:
                client[key] = value
        elif kind == "ARP":
            tokens = ",".join(parts[1:]).split(",")
            for index in range(0, len(tokens) - 1, 2):
                ip, mac = tokens[index].strip(), tokens[index + 1].strip().upper()
                if ip and mac:
                    arp[mac] = ip
    for band, entry in bands.items():
        entry["channel"] = freq_to_channel(entry.get("freq"), band)
    for client in clients.values():
        client["ip"] = arp.get(client["mac"])
        entry = bands.get(client["band"]) or {}
        client["vap"] = entry.get("vap")
        client["preferred"] = None
    return {
        "bands": bands,
        "clients": sorted(clients.values(),
                          key=lambda item: (item["band"], item["mac"])),
    }


def build_btm(mac, current_vap, target_band, bands):
    """Build the hostapd BSS transition request toward a target band."""
    target = bands.get(target_band) or {}
    bssid = target.get("bssid")
    channel = target.get("channel")
    opclass = target.get("opclass")
    if not bssid or channel is None or opclass is None:
        raise DeviceError(f"The {target_band} GHz target BSS is unavailable.")
    return (
        f"hostapd_cli -i {current_vap} bss_tm_req {mac} "
        f"disassoc_imminent=1 neighbor={bssid},0x0000,{opclass},{channel},9"
    )


def apply_script(band, channel, htmode, power):
    """The vendor path: the exact UCI values, commit, one bounded reload."""
    if not re.fullmatch(r"[A-Z]+\d+", htmode or ""):
        raise DeviceError(f"Unsupported htmode {htmode!r}.")
    dev = BANDS[band]["dev"]
    return (
        f"uci set wireless.{dev}.channel='{channel}'\n"
        f"uci set wireless.{dev}.htmode='{htmode}'\n"
        f"uci set wireless.{dev}.txpower='{power}'\n"
        "uci commit wireless\n"
        "timeout -t 45 wifi reload >/tmp/.deco_bench_reload 2>&1\n"
        'echo "RELOAD|$?"\n'
        "rm -f /tmp/.deco_bench_reload\n"
    )


def reload_code(output):
    match = re.search(r"^RELOAD\|(-?\d+)$", output, re.MULTILINE)
    if not match:
        raise DeviceError("The reload command returned no status.")
    return int(match.group(1))


def verify_supported(status, band, channel, width):
    """Refuse a combination the device does not list for its own radio."""
    data = status["bands"].get(band)
    if not data:
        raise DeviceError(f"The {band} GHz band is missing from the device reading.")
    supported = data["live"].get("supported") or []
    if not supported:
        raise DeviceError("The device did not report its supported chanspecs.")
    if [channel, width] not in supported:
        raise DeviceError(
            f"The device does not offer channel {channel} at {width} MHz "
            f"on {band} GHz."
        )


def verify_applied(status, band, channel, width, power):
    """Raise unless the stored and live values match the trial profile."""
    data = status["bands"].get(band)
    if not data:
        raise DeviceError(f"The {band} GHz band is missing from the device reading.")
    if not status.get("pending_known", True):
        raise DeviceError("Could not confirm the pending wireless changes after the apply.")
    if status.get("pending_changes"):
        raise DeviceError("The device still has pending wireless changes after the apply.")
    expected = {
        "channel": str(channel), "htmode": width_htmode(width), "txpower": power,
    }
    for key, value in expected.items():
        if data["uci"].get(key) != value:
            raise DeviceError(
                f"Stored {key} is {data['uci'].get(key)!r}, expected {value!r}."
            )
    chanspec = data["live"].get("chanspec", "")
    if not chanspec_matches(chanspec, channel, width):
        raise DeviceError(
            f"Live chanspec {chanspec!r} does not show channel {channel} "
            f"at {width} MHz."
        )


def verify_restored(status, band, baseline):
    """Raise unless the saved UCI values are back and the radio reports."""
    data = status["bands"].get(band)
    if not data:
        raise DeviceError(f"The {band} GHz band is missing after the restore.")
    if not status.get("pending_known", True):
        raise DeviceError("Could not confirm the pending wireless changes after the restore.")
    if status.get("pending_changes"):
        raise DeviceError("The device still has pending wireless changes after the restore.")
    for key in WIRELESS_KEYS:
        if data["uci"].get(key) != baseline[key]:
            raise DeviceError(
                f"Restored {key} is {data['uci'].get(key)!r}, "
                f"expected {baseline[key]!r}."
            )
    live = data["live"]
    chanspec = live.get("chanspec")
    if not chanspec:
        raise DeviceError(f"The {band} GHz host VAP reported no chanspec.")
    saved_channel = baseline["channel"]
    if saved_channel.isdigit() and int(saved_channel) != 0:
        expected_width = htmode_width(baseline["htmode"])
        if (chanspec_channel(chanspec) != int(saved_channel)
                or (expected_width is not None
                    and chanspec_width(chanspec) != expected_width)):
            raise DeviceError(
                f"Live chanspec {chanspec!r} does not show the saved channel "
                f"{saved_channel}."
            )


def _evidence(live):
    """Snapshot what the driver reported at one moment of a trial."""
    chanim = live.get("chanim") or {}
    return {
        "chanspec": live.get("chanspec"),
        "channel": live.get("channel"),
        "width": live.get("width"),
        "noise_dbm": live.get("noise_dbm"),
        "chan_util": chanim.get("chan_util"),
        "obss": chanim.get("obss"),
        "nocat": chanim.get("nocat"),
        "clients": live.get("clients"),
        "at": time.time(),
    }


def _label(value):
    """Escape a Prometheus label value."""
    return (str(value).replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n"))


def metrics_text(snapshot):
    """Expose the cached radio state in Prometheus text format."""
    lines = [
        "# HELP deco_device_up Whether the cockpit can read the TEST unit.",
        "# TYPE deco_device_up gauge",
        f"deco_device_up {1 if snapshot.get('available') else 0}",
    ]
    status = snapshot.get("status") or {}
    bands = status.get("bands") or {}
    fields = (
        ("deco_radio_live_channel", "Live primary channel.",
         lambda live, chanim, uci: live.get("channel")),
        ("deco_radio_width_mhz", "Live channel width in MHz.",
         lambda live, chanim, uci: live.get("width")),
        ("deco_radio_noise_dbm", "Noise floor in dBm.",
         lambda live, chanim, uci: live.get("noise_dbm")),
        ("deco_radio_chan_util_pct", "Driver channel utilization in percent.",
         lambda live, chanim, uci: chanim.get("chan_util")),
        ("deco_radio_obss_pct", "Airtime from overlapping BSSs in percent.",
         lambda live, chanim, uci: chanim.get("obss")),
        ("deco_radio_nocat_pct", "Airtime from uncategorised energy in percent.",
         lambda live, chanim, uci: chanim.get("nocat")),
        ("deco_radio_clients", "Associated clients on the host VAP.",
         lambda live, chanim, uci: live.get("clients")),
        ("deco_radio_configured_channel", "Stored UCI channel; 0 means auto.",
         lambda live, chanim, uci: uci.get("channel")),
    )
    for name, help_text, getter in fields:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        for band, data in sorted(bands.items()):
            live = data.get("live") or {}
            chanim = live.get("chanim") or {}
            value = getter(live, chanim, data.get("uci") or {})
            if value is None or value == "":
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            lines.append(f'{name}{{band="{_label(band)}"}} {number}')
    levels = [
        (band, data["uci"].get("txpower"))
        for band, data in sorted(bands.items())
        if (data.get("uci") or {}).get("txpower")
    ]
    if levels:
        lines.append("# HELP deco_radio_txpower_level Stored transmit power level.")
        lines.append("# TYPE deco_radio_txpower_level gauge")
        for band, level in levels:
            lines.append(
                f'deco_radio_txpower_level{{band="{_label(band)}",'
                f'level="{_label(level)}"}} 1'
            )
    trial = snapshot.get("trial")
    if trial:
        lines.append("# HELP deco_device_trial The current or last bench trial.")
        lines.append("# TYPE deco_device_trial gauge")
        lines.append(
            f'deco_device_trial{{band="{_label(trial["band"])}",'
            f'channel="{_label(trial["channel"])}",'
            f'width="{_label(trial["width"])}",'
            f'state="{_label(trial["state"])}"}} 1'
        )
    return "\n".join(lines) + "\n"


class RootTransport:
    """One root-channel session per operation."""

    def __init__(self, host=None, key=None):
        self.host = host
        self.key = key
        self._channel = None

    def __enter__(self):
        import deco_root

        try:
            _, self._channel, self._session = deco_root.open_channel(
                self.host or deco_root.HOST, self.key or deco_root.KEY,
                connect_timeout=4,
            )
        except Exception as exc:
            raise DeviceUnavailable(f"Root channel unavailable: {exc}") from exc
        return self

    def __exit__(self, *_):
        if self._channel is not None:
            self._channel.close()
            self._channel = None

    @property
    def exec_path(self):
        """'inject' on 1.4.3, 'cache' once 0xC505 is validated (1.5.1)."""
        return getattr(self._session, "exec_path", None)

    def run(self, cmd, timeout=45):
        import deco_root

        try:
            return deco_root.run(self._session, cmd, timeout=timeout)
        except TimeoutError as exc:
            detail = str(exc).strip()
            if detail and "did not finish within" not in detail:
                # The exec path itself failed, for example the LuCI route
                # cache on 1.5.1 when the node's web server is down, rather
                # than the command running too long.
                raise DeviceError(f"Root exec failed: {detail}") from exc
            raise DeviceError(f"The device did not answer within {timeout}s.") from exc
        except Exception as exc:
            raise DeviceError(f"Root command failed: {exc}") from exc

    def status(self):
        return parse_status(self.run(STATUS_SCRIPT, timeout=60))

    def apply(self, band, channel, htmode, power):
        script = apply_script(band, channel, htmode, power)
        code = reload_code(self.run(script, timeout=120))
        if code != 0:
            raise DeviceError(f"wifi reload returned {code}.")
        return code


class PasswordTransport(RootTransport):
    """Root session authenticated with the TP-Link ID when key forwarding fails.

    After a reboot the stock Dropbear accepts the root key but refuses TCP
    forwarding for it, while the vendor's sys-account password path still
    forwards to tmpsvr. Credentials come from the environment or the ignored
    work/keys/deco.env.
    """

    def __init__(self, host=None, email=None, password=None):
        super().__init__(host=host)
        self.email = email
        self.password = password

    def __enter__(self):
        import deco_root
        import deco_root_all

        deco_root_all.load_env_file(deco_root_all.DEFAULT_ENV)
        email = self.email or os.environ.get("DECO_EMAIL")
        password = self.password or os.environ.get("DECO_PASSWORD")
        if not (email and password):
            raise DeviceUnavailable(
                "The root key cannot forward and no TP-Link ID is configured."
            )
        host = self.host or deco_root.HOST
        known = deco_root_all.load_json(deco_root_all.DEFAULT_KNOWN, {})
        for attempt in (0, 1):
            try:
                _, self._channel, self._session, _ = deco_root_all.connect_password(
                    host, email, password, known, True, False, 8,
                )
                break
            except RuntimeError as exc:
                if attempt == 0 and "host key mismatch" in str(exc):
                    known.pop(host, None)
                    continue
                raise DeviceUnavailable(
                    f"Password root channel unavailable: {exc}",
                ) from exc
            except Exception as exc:
                raise DeviceUnavailable(
                    f"Password root channel unavailable: {exc}",
                ) from exc
        else:
            raise DeviceUnavailable("Password root channel unavailable.")
        deco_root_all.save_json(deco_root_all.DEFAULT_KNOWN, known)
        return self


class DeviceController:
    """Read the TEST unit and run one guarded radio trial at a time."""

    def __init__(self, transport_factory=None, database=None,
                 hold=DEFAULT_HOLD_SECONDS, verify_attempts=6, verify_delay=1.0,
                 sample_interval=20, recovery_poll=5.0, recovery_retry=60.0):
        self._factory = transport_factory or RootTransport
        self._database = Path(database) if database else None
        self._hold_seconds = hold
        self._verify_attempts = verify_attempts
        self._verify_delay = verify_delay
        self._state_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._status = None
        self._status_at = 0.0
        self._trial = None
        self._thread = None
        self._decision = None
        self._wake = threading.Event()
        self._active = False
        self._reachable = None
        self._last_error = None
        self._journal_error = None
        self._recovery_poll = recovery_poll
        self._recovery_retry = recovery_retry
        self._sample_interval = float(sample_interval)
        self._last_recorded = 0.0
        self._clients = (0.0, None)
        self._sampler = None
        self._sampler_stop = None
        self._schema()
        self._recover()

    # ── journal ─────────────────────────────────────────────────────────
    def _connect(self):
        if self._database is None:
            return None
        try:
            self._database.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._database, timeout=10)
        except (OSError, sqlite3.Error) as exc:
            self._journal_error = str(exc)
            return None
        db.row_factory = sqlite3.Row
        return db

    def _schema(self):
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS device_trials (
                        id TEXT PRIMARY KEY, started_at REAL NOT NULL,
                        band TEXT NOT NULL, channel INTEGER NOT NULL,
                        width INTEGER NOT NULL, power TEXT NOT NULL,
                        old_channel TEXT, old_width TEXT, old_power TEXT,
                        state TEXT NOT NULL, detail TEXT, ends_at REAL,
                        updated_at REAL NOT NULL, heartbeat REAL,
                        applied_chanspec TEXT, applied_chan_util INTEGER,
                        applied_noise_dbm INTEGER, restored_chanspec TEXT,
                        restored_chan_util INTEGER, restored_noise_dbm INTEGER
                    );
                    CREATE INDEX IF NOT EXISTS device_trials_started
                        ON device_trials(started_at);
                    CREATE TABLE IF NOT EXISTS radio_samples (
                        at REAL, band TEXT, chanspec TEXT, channel INTEGER,
                        width INTEGER, noise_dbm INTEGER, chan_util INTEGER,
                        obss INTEGER, nocat INTEGER, nopkt INTEGER,
                        inbss INTEGER, glitch INTEGER, badplcp INTEGER,
                        clients INTEGER
                    );
                    CREATE INDEX IF NOT EXISTS radio_samples_band_at
                        ON radio_samples(band, at);
                    CREATE TABLE IF NOT EXISTS client_prefs (
                        mac TEXT PRIMARY KEY, band TEXT NOT NULL,
                        updated_at REAL NOT NULL
                    );
                """)
                columns = {
                    row[1] for row in db.execute("PRAGMA table_info(device_trials)")
                }
                for name, kind in (
                    ("band", "TEXT"), ("width", "INTEGER"), ("heartbeat", "REAL"),
                    ("applied_chanspec", "TEXT"), ("applied_chan_util", "INTEGER"),
                    ("applied_noise_dbm", "INTEGER"), ("restored_chanspec", "TEXT"),
                    ("restored_chan_util", "INTEGER"), ("restored_noise_dbm", "INTEGER"),
                ):
                    if name not in columns:
                        db.execute(
                            f"ALTER TABLE device_trials ADD COLUMN {name} {kind}"
                        )
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def _insert(self, db, trial):
        baseline = trial.get("baseline") or {}
        applied = trial.get("applied") or {}
        restored = trial.get("restored") or {}
        db.execute(
            "INSERT INTO device_trials "
            "(id, started_at, band, channel, width, power, old_channel, "
            " old_width, old_power, state, detail, ends_at, updated_at, "
            " heartbeat, applied_chanspec, applied_chan_util, "
            " applied_noise_dbm, restored_chanspec, restored_chan_util, "
            " restored_noise_dbm) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET state = excluded.state, "
            "detail = excluded.detail, ends_at = excluded.ends_at, "
            "old_channel = excluded.old_channel, "
            "old_width = excluded.old_width, "
            "old_power = excluded.old_power, updated_at = excluded.updated_at, "
            "heartbeat = excluded.heartbeat, "
            "applied_chanspec = excluded.applied_chanspec, "
            "applied_chan_util = excluded.applied_chan_util, "
            "applied_noise_dbm = excluded.applied_noise_dbm, "
            "restored_chanspec = excluded.restored_chanspec, "
            "restored_chan_util = excluded.restored_chan_util, "
            "restored_noise_dbm = excluded.restored_noise_dbm",
            (
                trial["id"], trial["started_at"], trial["band"],
                trial["channel"], trial["width"], trial["power"],
                baseline.get("channel"), baseline.get("htmode"),
                baseline.get("txpower"), trial["state"],
                trial.get("detail"), trial.get("ends_at"), time.time(),
                time.time(), applied.get("chanspec"),
                applied.get("chan_util"), applied.get("noise_dbm"),
                restored.get("chanspec"), restored.get("chan_util"),
                restored.get("noise_dbm"),
            ),
        )

    def _write(self, trial):
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                self._insert(db, trial)
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def _claim(self, trial):
        """Insert the trial row under an immediate lock, or refuse to start."""
        db = self._connect()
        if db is None:
            return ("The trial journal is unavailable; refusing a trial that "
                    "cannot be recovered.")
        try:
            db.isolation_level = None
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id, state, heartbeat FROM device_trials "
                "ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if row is not None and row["state"] in RECOVERABLE_STATES:
                db.rollback()
                heartbeat = _row_value(row, "heartbeat")
                if heartbeat is not None and time.time() - heartbeat <= RECOVERY_STALE_SECONDS:
                    return "Another control process owns an active trial."
                return ("An unfinished trial must be recovered first; restart "
                        "the cockpit to recover it.")
            self._insert(db, trial)
            db.commit()
            return None
        except sqlite3.Error as exc:
            try:
                db.rollback()
            except sqlite3.Error:
                pass
            self._journal_error = str(exc)
            return ("The trial journal is unavailable; refusing a trial that "
                    "cannot be recovered.")
        finally:
            db.close()

    def _claim_recovery(self, trial_id):
        """Claim a stale recoverable row atomically, or False if someone else holds it."""
        db = self._connect()
        if db is None:
            return True
        placeholders = ", ".join("?" for _ in RECOVERABLE_STATES)
        stale_before = time.time() - RECOVERY_STALE_SECONDS
        try:
            with db:
                cursor = db.execute(
                    "UPDATE device_trials SET state = 'restoring', heartbeat = ? "
                    f"WHERE id = ? AND (heartbeat IS NULL OR heartbeat < ?) "
                    f"AND state IN ({placeholders})",
                    (time.time(), trial_id, stale_before, *RECOVERABLE_STATES),
                )
            return cursor.rowcount == 1
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return True
        finally:
            db.close()

    def _last(self):
        db = self._connect()
        if db is None:
            return None
        try:
            row = db.execute(
                "SELECT * FROM device_trials ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return None
        finally:
            db.close()
        if row is None:
            return None
        baseline = None
        if row["old_channel"] is not None:
            baseline = {
                "channel": row["old_channel"], "htmode": row["old_width"],
                "txpower": row["old_power"],
            }
        applied = None
        if _row_value(row, "applied_chanspec") is not None:
            applied = {
                "chanspec": row["applied_chanspec"],
                "chan_util": _row_value(row, "applied_chan_util"),
                "noise_dbm": _row_value(row, "applied_noise_dbm"),
            }
        restored = None
        if _row_value(row, "restored_chanspec") is not None:
            restored = {
                "chanspec": row["restored_chanspec"],
                "chan_util": _row_value(row, "restored_chan_util"),
                "noise_dbm": _row_value(row, "restored_noise_dbm"),
            }
        return {
            "id": row["id"], "started_at": row["started_at"],
            "band": _row_value(row, "band"), "channel": row["channel"],
            "width": _row_value(row, "width"), "power": row["power"],
            "state": row["state"], "detail": row["detail"],
            "ends_at": row["ends_at"], "baseline": baseline,
            "heartbeat": _row_value(row, "heartbeat"),
            "applied": applied, "restored": restored,
        }

    def trial_row(self, trial_id):
        """Return a journal row's owner state without loading the trial."""
        db = self._connect()
        if db is None:
            return None
        try:
            row = db.execute(
                "SELECT id, state, heartbeat FROM device_trials WHERE id = ?",
                (trial_id,),
            ).fetchone()
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return None
        finally:
            db.close()
        return dict(row) if row else None

    def _heartbeat(self, trial_id):
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                db.execute(
                    "UPDATE device_trials SET heartbeat = ? WHERE id = ?",
                    (time.time(), trial_id),
                )
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def trials(self, limit=12):
        """Return the most recent journal rows for the cockpit log."""
        db = self._connect()
        if db is None:
            return []
        try:
            rows = db.execute(
                "SELECT id, started_at, band, channel, width, power, state, detail, "
                "applied_chanspec, applied_chan_util, applied_noise_dbm, "
                "restored_chanspec, restored_chan_util, restored_noise_dbm "
                "FROM device_trials ORDER BY started_at DESC LIMIT ?", (limit,),
            ).fetchall()
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return []
        finally:
            db.close()
        return [dict(row) for row in rows]

    def _recover(self):
        """Prepare to restore the saved values after a stopped cockpit."""
        last = self._last()
        if not last or last["state"] not in RECOVERABLE_STATES:
            return
        if not last["baseline"]:
            last["state"] = "failed"
            last["detail"] = (
                "An unfinished trial has no saved values; it is closed "
                "without a device change."
            )
            with self._state_lock:
                self._trial = last
            self._write(last)
            return
        if last["band"] not in BANDS or last["width"] not in TRIAL_WIDTHS:
            last["state"] = "recovery_failed"
            last["detail"] = (
                "An unfinished trial has no usable band or width; its saved "
                f"values are in the journal: {last['baseline']}."
            )
            with self._state_lock:
                self._trial = last
            self._write(last)
            return
        last["state"] = "interrupted"
        last["detail"] = (
            "An unfinished trial was found; restoring the saved values."
        )
        with self._state_lock:
            self._trial = last
        thread = threading.Thread(
            target=self._recover_trial, args=(deepcopy(last),), daemon=True,
        )
        with self._state_lock:
            self._thread = thread
        thread.start()

    def _recover_trial(self, trial):
        """Wait for a stale owner, claim the row, then restore with retries."""
        while True:
            while True:
                row = self.trial_row(trial["id"])
                if row is None:
                    return
                if row["state"] not in RECOVERABLE_STATES:
                    with self._state_lock:
                        if self._trial and self._trial["id"] == trial["id"]:
                            self._trial["state"] = row["state"]
                            self._trial["detail"] = (
                                "The trial owner finished before recovery ran."
                            )
                    return
                heartbeat = row.get("heartbeat")
                if (heartbeat is None
                        or time.time() - heartbeat > RECOVERY_STALE_SECONDS):
                    break
                time.sleep(self._recovery_poll)
            if self._claim_recovery(trial["id"]):
                break
            time.sleep(self._recovery_poll)
        beat_stop = threading.Event()
        beat = None
        try:
            beat = threading.Thread(
                target=self._beat_loop, args=(trial["id"], beat_stop), daemon=True,
            )
            beat.start()
        except Exception:
            beat = None
        try:
            while True:
                try:
                    with self._io_lock, self._factory() as transport:
                        self._restore(transport, trial["id"], trial["baseline"])
                except Exception as exc:
                    with self._state_lock:
                        self._reachable = False
                        self._last_error = str(exc)
                    self._patch(trial["id"], state="recovery_failed", detail=str(exc))
                current = self.trial_state()
                if current and current["state"] == "restored":
                    return
                row = self.trial_row(trial["id"])
                if row is None or row["state"] not in RECOVERABLE_STATES:
                    return
                time.sleep(self._recovery_retry)
        finally:
            beat_stop.set()
            if beat is not None:
                beat.join(1)

    # ── trial state ─────────────────────────────────────────────────────
    def _patch(self, trial_id, **fields):
        with self._state_lock:
            trial = self._trial
            if not trial or trial["id"] != trial_id:
                return None
            trial.update(fields)
            trial["updated_at"] = time.time()
            self._write(trial)
            return deepcopy(trial)

    def _remember(self, status, force=False):
        with self._state_lock:
            self._status = deepcopy(status)
            self._status_at = time.time()
            self._reachable = True
            self._last_error = None
        self._record(status, force)

    def _record(self, status, force=False):
        """Keep a radio sample per band, at most once per sample interval."""
        if self._database is None:
            return
        at = status.get("read_at") or time.time()
        with self._state_lock:
            if not force and at - self._last_recorded < self._sample_interval:
                return
            self._last_recorded = at
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                for band, data in status["bands"].items():
                    live = data["live"]
                    chanim = live.get("chanim") or {}
                    db.execute(
                        "INSERT INTO radio_samples VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            at, band, live.get("chanspec"), live.get("channel"),
                            live.get("width"), live.get("noise_dbm"),
                            chanim.get("chan_util"), chanim.get("obss"),
                            chanim.get("nocat"), chanim.get("nopkt"),
                            chanim.get("inbss"), chanim.get("glitch"),
                            chanim.get("badplcp"), live.get("clients"),
                        ),
                    )
                db.execute("DELETE FROM radio_samples WHERE at < ?", (at - 86400,))
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def history(self, limit=60):
        """Return the most recent radio samples per band, oldest first."""
        db = self._connect()
        if db is None:
            return {}
        try:
            rows = db.execute(
                "SELECT at, band, chanspec, channel, width, noise_dbm, "
                "chan_util, obss, nocat, clients FROM radio_samples "
                "ORDER BY at DESC LIMIT ?", (limit * len(BANDS),),
            ).fetchall()
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return {}
        finally:
            db.close()
        out = {band: [] for band in BANDS}
        for row in reversed(rows):
            out.setdefault(row["band"], []).append(dict(row))
        return out

    def start_sampler(self, interval=20):
        """Read the device on a timer so the history exists without a browser."""
        if self._database is None or self._sampler is not None or interval <= 0:
            return False
        self._sample_interval = float(interval)
        self._sampler_stop = threading.Event()
        self._sampler = threading.Thread(target=self._sample_loop, daemon=True)
        self._sampler.start()
        return True

    def _sample_loop(self):
        while not self._sampler_stop.wait(self._sample_interval):
            if not self._io_lock.acquire(blocking=False):
                continue
            try:
                with self._factory() as transport:
                    self._remember(self._read_status(transport), force=True)
            except Exception as exc:
                with self._state_lock:
                    self._reachable = False
                    self._last_error = str(exc)
            finally:
                self._io_lock.release()

    def _params(self, trial_id):
        with self._state_lock:
            trial = self._trial
            if not trial or trial["id"] != trial_id:
                raise DeviceBusy("This trial is no longer active.")
            return trial["band"], trial["channel"], trial["width"], trial["power"]

    def wait(self, timeout=10.0):
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def trial_state(self):
        with self._state_lock:
            return deepcopy(self._trial)

    def shutdown(self, timeout=90):
        """Ask a holding trial to restore and wait for the worker."""
        if self._sampler_stop is not None:
            self._sampler_stop.set()
        with self._state_lock:
            if self._trial and self._trial["state"] == "holding":
                if self._decision is None:
                    self._decision = "restore"
                self._wake.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        if self._sampler is not None:
            self._sampler.join(2)
        return thread is None or not thread.is_alive()

    @staticmethod
    def _guard(status):
        _guard_status(status)

    # ── public operations ───────────────────────────────────────────────
    def snapshot(self, max_age=STATUS_MAX_AGE):
        with self._state_lock:
            trial = deepcopy(self._trial)
            status = deepcopy(self._status)
            fresh = self._status is not None and time.time() - self._status_at <= max_age
        error = None
        if not fresh:
            if self._io_lock.acquire(blocking=False):
                try:
                    with self._factory() as transport:
                        status = transport.status()
                    self._remember(status)
                except DeviceError as exc:
                    error = str(exc)
                    with self._state_lock:
                        self._reachable = False
                        self._last_error = str(exc)
                finally:
                    self._io_lock.release()
            elif status is None:
                error = "A bench trial is in progress and no reading is cached yet."
        with self._state_lock:
            if error is None and self._reachable is False:
                error = self._last_error or "The device did not answer the last read."
            journal_error = self._journal_error
        return {
            "available": error is None,
            "error": error,
            "status": status if status else None,
            "trial": trial,
            "history": self.history(),
            "trials": self.trials(),
            "hold_seconds": self._hold_seconds,
            "journal_error": journal_error,
        }

    def _prefs(self):
        db = self._connect()
        if db is None:
            return {}
        try:
            rows = db.execute("SELECT mac, band FROM client_prefs").fetchall()
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
            return {}
        finally:
            db.close()
        return {row["mac"].upper(): row["band"] for row in rows}

    def _with_prefs(self, data):
        prefs = self._prefs()
        out = deepcopy(data)
        for client in out["clients"]:
            client["preferred"] = prefs.get(client["mac"])
        out["preferences"] = prefs
        return out

    def clients_snapshot(self, max_age=8.0):
        with self._state_lock:
            cached_at, cached = self._clients
            if cached is not None and time.time() - cached_at <= max_age:
                return self._with_prefs(cached)
        if not self._io_lock.acquire(blocking=False):
            with self._state_lock:
                cached = self._clients[1]
            if cached is None:
                raise DeviceBusy(
                    "A bench trial is in progress and no client reading is cached yet."
                )
            return self._with_prefs(cached)
        try:
            with self._factory() as transport:
                text = transport.run(CLIENTS_SCRIPT, timeout=60)
            data = parse_clients(text)
            with self._state_lock:
                self._clients = (time.time(), data)
            return self._with_prefs(data)
        finally:
            self._io_lock.release()

    def steer(self, mac, band):
        mac = (mac or "").strip().upper()
        if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", mac):
            raise ValueError("Enter a client MAC address.")
        if band not in BANDS:
            raise ValueError("Choose the 2.4, 5 or 6 GHz band.")
        if not self._io_lock.acquire(blocking=False):
            raise DeviceBusy("A bench trial is in progress; try again after it finishes.")
        try:
            with self._factory() as transport:
                text = transport.run(CLIENTS_SCRIPT, timeout=60)
                data = parse_clients(text)
                client = next(
                    (item for item in data["clients"] if item["mac"] == mac), None,
                )
                if client is None:
                    raise DeviceError("That client is not associated.")
                if client["band"] == band:
                    self._save_pref(mac, band)
                    return {
                        "sent": False, "from": client["band"], "to": band,
                        "detail": "The client is already on that band.",
                        "output": "",
                    }
                command = build_btm(mac, client["vap"], band, data["bands"])
                output = transport.run(f"{command} 2>&1", timeout=25).strip()
                target_vap = (data["bands"].get(band) or {}).get("vap")
                lines = []
                if target_vap:
                    lines += [f"wl -i {target_vap} macmode 1",
                              f"wl -i {target_vap} mac none"]
                for name, entry in data["bands"].items():
                    if name == band:
                        continue
                    vap = entry.get("vap")
                    if not vap:
                        continue
                    lines += [f"wl -i {vap} macmode 1", f"wl -i {vap} mac {mac}"]
                lines.append(f"wl -i {client['vap']} deauthenticate {mac}")
                forced = transport.run("\n".join(lines) + "\n", timeout=40).strip()
                with self._state_lock:
                    self._clients = (time.time(), data)
                self._save_pref(mac, band)
                return {
                    "sent": True, "from": client["band"], "to": band,
                    "detail": ("Steering request sent and the other bands are "
                               "blocked; the client should move."),
                    "output": output, "force_output": forced,
                }
        finally:
            self._io_lock.release()

    def release_client(self, mac):
        mac = (mac or "").strip().upper()
        self.clear_pref(mac)
        if not self._io_lock.acquire(blocking=False):
            raise DeviceBusy("A bench trial is in progress; try again after it finishes.")
        try:
            with self._factory() as transport:
                transport.run(
                    "for v in wl22 wl02 wl11; do wl -i $v macmode 1; "
                    "wl -i $v mac none; done",
                    timeout=30,
                )
        finally:
            self._io_lock.release()
        return {"released": True, "mac": mac}

    def _save_pref(self, mac, band):
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                db.execute(
                    "INSERT INTO client_prefs VALUES (?, ?, ?) "
                    "ON CONFLICT(mac) DO UPDATE SET band = excluded.band, "
                    "updated_at = excluded.updated_at",
                    (mac, band, time.time()),
                )
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def clear_pref(self, mac):
        mac = (mac or "").strip().upper()
        db = self._connect()
        if db is None:
            return
        try:
            with db:
                db.execute("DELETE FROM client_prefs WHERE mac = ?", (mac,))
        except sqlite3.Error as exc:
            self._journal_error = str(exc)
        finally:
            db.close()

    def _baseline_saved(self, trial_id, baseline):
        row = self._last()
        if not row or row["id"] != trial_id:
            return False
        saved = row.get("baseline") or {}
        return all(saved.get(key) == baseline[key] for key in WIRELESS_KEYS)

    def _read_status(self, transport):
        try:
            return transport.status()
        except Exception as exc:
            with self._state_lock:
                self._reachable = False
                self._last_error = str(exc)
            raise

    def start_trial(self, band, channel, width, power):
        if band not in BANDS:
            raise ValueError("Choose the 2.4, 5 or 6 GHz band.")
        if type(channel) is not int or not 1 <= channel <= 233:
            raise ValueError("Enter a channel number from 1 to 233.")
        if type(width) is not int or width not in TRIAL_WIDTHS:
            raise ValueError("Choose a width of 20, 40, 80 or 160 MHz.")
        if power not in TRIAL_POWERS:
            raise ValueError("Choose low, middle or high power.")
        with self._state_lock:
            if self._active or (self._thread is not None and self._thread.is_alive()):
                raise DeviceBusy("A bench trial is already in progress.")
            if self._trial and self._trial["state"] in ("interrupted", "recovery_failed"):
                raise DeviceBusy("An earlier trial is still being recovered.")
            trial = {
                "id": uuid.uuid4().hex[:12], "band": band, "channel": channel,
                "width": width, "power": power,
                "state": "applying", "detail": None,
                "started_at": time.time(), "updated_at": time.time(),
                "ends_at": None, "baseline": None, "applied": None, "restored": None,
            }
        problem = self._claim(trial)
        if problem:
            raise DeviceBusy(problem)
        with self._state_lock:
            self._active = True
            self._decision = None
            self._wake.clear()
            self._trial = trial
            thread = threading.Thread(
                target=self._run_trial, args=(trial["id"],), daemon=True,
            )
            self._thread = thread
        try:
            thread.start()
        except Exception:
            with self._state_lock:
                self._active = False
            self._patch(trial["id"], state="failed",
                        detail="The trial worker could not start.")
            raise
        return deepcopy(trial)

    def keep(self):
        with self._state_lock:
            trial = self._trial
            if not trial or trial["state"] != "holding":
                raise DeviceError("No trial is holding; nothing to keep.")
            if self._decision is not None:
                raise DeviceError(f"The trial already has a '{self._decision}' decision.")
            self._decision = "keep"
            self._wake.set()
            return deepcopy(trial)

    def restore_now(self):
        with self._state_lock:
            trial = self._trial
            if not trial or trial["state"] != "holding":
                raise DeviceError("No trial is holding; nothing to restore.")
            if self._decision is not None:
                raise DeviceError(f"The trial already has a '{self._decision}' decision.")
            self._decision = "restore"
            self._wake.set()
            return deepcopy(trial)

    # ── transaction ─────────────────────────────────────────────────────
    def _beat_loop(self, trial_id, stop):
        while not stop.wait(10.0):
            self._heartbeat(trial_id)

    def _run_trial(self, trial_id):
        beat_stop = threading.Event()
        try:
            beat = threading.Thread(
                target=self._beat_loop, args=(trial_id, beat_stop), daemon=True,
            )
            beat.start()
        except Exception as exc:
            with self._state_lock:
                self._active = False
            self._patch(trial_id, state="failed",
                        detail=f"The heartbeat worker could not start: {exc}")
            return
        restore_needed = False
        try:
            with self._io_lock, self._factory() as transport:
                status = self._read_status(transport)
                self._remember(status)
                self._guard(status)
                band, channel, width, power = self._params(trial_id)
                verify_supported(status, band, channel, width)
                baseline = {
                    key: status["bands"][band]["uci"].get(key)
                    for key in WIRELESS_KEYS
                }
                if not all(baseline.values()):
                    raise DeviceError(f"The {band} GHz baseline is incomplete.")
                if not re.fullmatch(r"[A-Z]+\d+", baseline["htmode"] or ""):
                    raise DeviceError(
                        f"The saved htmode {baseline['htmode']!r} cannot be "
                        "replayed; refusing."
                    )
                self._patch(trial_id, baseline=baseline, state="applying")
                if not self._baseline_saved(trial_id, baseline):
                    raise DeviceError(
                        "The saved values could not be journaled; refusing to "
                        "change the radio."
                    )
                restore_needed = True
                transport.apply(band, channel, width_htmode(width), power)
                after = self._read_verified(
                    transport, band, channel, width, power,
                )
                self._patch(
                    trial_id, state="holding", ends_at=time.time() + self._hold_seconds,
                    applied=_evidence(after["bands"][band]["live"]),
                )
                decision = self._hold(transport, trial_id)
                if decision == "keep":
                    final = self._read_status(transport)
                    self._remember(final)
                    verify_applied(final, band, channel, width, power)
                    self._patch(trial_id, state="kept", detail="Trial retained.")
                else:
                    self._restore(transport, trial_id, baseline)
        except DeviceError as exc:
            self._fail(trial_id, str(exc), restore=restore_needed)
        except Exception as exc:  # keep the journal truthful on unexpected errors
            self._fail(trial_id, f"Unexpected {type(exc).__name__}: {exc}",
                       restore=restore_needed)
        finally:
            beat_stop.set()
            beat.join(1)
            with self._state_lock:
                self._active = False

    def _read_verified(self, transport, band, channel, width, power):
        last = None
        for attempt in range(self._verify_attempts):
            status = self._read_status(transport)
            self._remember(status)
            try:
                verify_applied(status, band, channel, width, power)
                return status
            except DeviceError as exc:
                last = exc
            if attempt < self._verify_attempts - 1:
                time.sleep(self._verify_delay)
        raise last

    def _read_restored(self, transport, band, baseline):
        last = None
        for attempt in range(self._verify_attempts):
            status = self._read_status(transport)
            self._remember(status)
            try:
                verify_restored(status, band, baseline)
                return status
            except DeviceError as exc:
                last = exc
            if attempt < self._verify_attempts - 1:
                time.sleep(self._verify_delay)
        raise last

    def _hold(self, transport, trial_id):
        while True:
            with self._state_lock:
                if self._decision:
                    return self._decision
                ends_at = self._trial["ends_at"] if self._trial else None
            remaining = (ends_at or 0) - time.time()
            if remaining <= 0:
                return "restore"
            self._wake.wait(min(remaining, 5.0))
            with self._state_lock:
                if self._decision:
                    return self._decision
            try:
                self._remember(self._read_status(transport))
            except DeviceError as exc:
                self._patch(trial_id, detail=f"Live read failed during the hold: {exc}")

    def _restore(self, transport, trial_id, baseline):
        with self._state_lock:
            trial = self._trial
            band = trial["band"] if trial and trial["id"] == trial_id else None
        self._patch(trial_id, state="restoring")
        try:
            if band is None:
                raise DeviceError("The trial band is no longer known.")
            transport.apply(
                band,
                int(baseline["channel"]) if baseline["channel"].isdigit() else 0,
                baseline["htmode"], baseline["txpower"],
            )
            after = self._read_restored(transport, band, baseline)
            self._patch(
                trial_id, state="restored", detail="Saved values restored.",
                restored=_evidence(after["bands"][band]["live"]),
            )
        except DeviceError as exc:
            self._patch(
                trial_id, state="restore_failed",
                detail=f"Restore failed: {exc}. Saved values: "
                       f"channel={baseline['channel']} width={baseline['htmode']} "
                       f"power={baseline['txpower']}.",
            )

    def _fail(self, trial_id, detail, restore=True):
        with self._state_lock:
            trial = self._trial
            if not trial or trial["id"] != trial_id:
                return
            started = (restore and trial["state"] in ("applying", "holding")
                       and trial["baseline"])
            if not started:
                trial.update(state="failed", detail=detail, updated_at=time.time())
                self._write(trial)
                return
            baseline = deepcopy(trial["baseline"])
        try:
            with self._factory() as transport:
                self._patch(trial_id, detail=detail)
                self._restore(transport, trial_id, baseline)
                with self._state_lock:
                    restored_ok = bool(
                        self._trial and self._trial["id"] == trial_id
                        and self._trial["state"] == "restored"
                    )
                if restored_ok:
                    self._patch(trial_id, detail=f"{detail} Saved values were restored.")
        except Exception as exc:
            self._patch(
                trial_id, state="restore_failed",
                detail=f"{detail} Restore also failed: {exc}.",
            )


def _guard_status(status):
    if status.get("target") != EXPECTED_TARGET:
        raise DeviceError(
            f"The device reports firmware target {status.get('target')!r}, "
            f"expected {EXPECTED_TARGET!r}."
        )
    if not status.get("pending_known", False):
        raise DeviceError(
            "Could not confirm the pending wireless changes; refusing the trial."
        )
    if status.get("pending_changes"):
        raise DeviceError(
            "The device has pending wireless changes; resolve them before a trial."
        )
    if status.get("console_lock"):
        raise DeviceError(
            "A console radio transaction holds the on-device lock at "
            f"{CONSOLE_LOCK}."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=None)
    parser.add_argument(
        "--database", type=Path,
        default=Path(__file__).resolve().parents[1] / "work" / "deco-bench.sqlite",
        help="trial journal; a working journal is required to start a trial",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    trial = sub.add_parser("trial")
    trial.add_argument("band", choices=BANDS)
    trial.add_argument("channel", type=int)
    trial.add_argument("width", type=int, choices=TRIAL_WIDTHS)
    trial.add_argument("power", choices=TRIAL_POWERS)
    trial.add_argument("--hold", type=int, default=DEFAULT_HOLD_SECONDS)
    trial.add_argument("--keep", action="store_true",
                       help="retain the profile instead of restoring it")
    args = parser.parse_args()

    hold = getattr(args, "hold", 0)
    controller = DeviceController(
        transport_factory=lambda: RootTransport(host=args.host),
        database=args.database, hold=hold,
    )
    if args.action == "status":
        print(json.dumps(controller.snapshot(), indent=2, sort_keys=True))
        return
    state = controller.start_trial(args.band, args.channel, args.width, args.power)
    print(f"Trial {state['id']}: {args.band} GHz ch {args.channel} "
          f"{args.width} MHz {args.power}.")
    kept = False
    while not controller.wait(1.0):
        current = controller.trial_state()
        if current["state"] == "holding" and args.keep and not kept:
            controller.keep()
            kept = True
        print(f"  {current['state']}: {current.get('detail') or '…'}", flush=True)
    current = controller.trial_state()
    print(json.dumps(current, indent=2, sort_keys=True))
    sys.exit(0 if current["state"] in ("kept", "restored") else 1)


if __name__ == "__main__":
    main()
