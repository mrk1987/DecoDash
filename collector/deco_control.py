"""Privileged control service for the Deco console.

Listens on a Unix socket (root:deco-monitor-view, 0660) and accepts one JSON
request per connection. Every action is allowlisted, validated and serialized;
results are JSON. The web process never sees the root key.

Actions:
  node_reboot      {node}
  client_block     {node, mac}
  client_unblock   {node, mac}
  radio_trial      {node, band, channel, width, power, hold}
  radio_apply      {node, band, channel, width, power[, country]}
  radio_country    {node, band, country}
  radio_knobs      {node, band, knobs{name: value}}   (experimental)
  ssid_toggle      {node, role, band, enabled}   (experimental apply path)
  wg_server        {node, command, ...}   (experimental, runtime-only)
  dns_status / dns_add_domain / dns_remove_domain / dns_restart
                   host-local DNS suite management (no node involved)
  dns_add_list / dns_update_list / dns_remove_list /
  dns_set_list_enabled
                   Pi-hole-style block lists: fetch by URL, update,
                   enable/disable, remove (dnsmasq conf-dir + metadata)
  dns_set_upstream {mode, servers[1..2]}
                   user-chosen upstream resolver (DoT via stubby or
                   plain direct); regenerates stubby.yml + the
                   dnsmasq server lines
   log_status / log_ring / log_set_remote
                    node log feed: remote-syslog config (stock ubox
                    logread -r push to the console box) + ring pull
   log_feed          host-local: the collector store (deco-log-collector)
   reboot_schedule   {node, command=status|apply, enable?, mode?, timepoints?}
                     vendor scheduled reboot (UCI reboot_schedule -> the
                     stock rsched -> tsched path)
   wifi_schedule     {node, command=status|apply, enable?, begin_time?,
                     end_time?, bands{2g,5g,6g}?}
                     vendor bedtime-off schedule (UCI
                     wifi_schedule_sync -> wifi-schedule daemon -> VAP
                     toggles + repacd restart; the window is the OFF window)
   traffic_stats     {node}   read-only traffic counters: tfstats ubus
                     (live per-client entries in bytes, WAN/sta totals) +
                     month_traffic UCI (monthly total/daily/client flows,
                     vendor units)
   upnp              {node, command=status|enable|disable}
                     vendor UPnP/IGD daemon (miniupnpd; gateway-role: the
                     init gates on sysmode=Router; config lives in upnpd +
                     upnpd_sync, which the init re-copies at every start)
   ddns              {node, command=status|set, provider?, domain?,
                     username?, password?}
                     vendor DDNS (noip/dyndns sections over OpenWrt
                     ddns-scripts; the tp-link provider is the app's own)
   port_forward      {node, command=list|add|remove, name?, proto?,
                     src_port?, target_ip?, target_port?}
                     stock OpenWrt firewall redirects (the node's
                     /lib/firewall shell engine: src_dport/dest_ip/
                     dest_port schema; gateway-role in carrying traffic)
   firewall          {node, command=status|add|remove, name?, src?,
                     proto?, target?, src_ip?, src_port?, dest_ip?,
                     dest_port?}
                     stock firewall zones (read-only view) + rule CRUD
                     (core_rule.sh schema; no enabled option)
   qos_status        {node}   read-only QoS readout: role gating,
                     bandwidth (profile.@qos), mode + app categories,
                     qos_v2/CSL, bandwidth_control, live tc state
   qos_set           {node, up_kbps?, down_kbps?}  v2: write the QoS line
                     rate (profile.qos rUpband/rDownband) + reload + readback
   dhcp_reservations {node, command=list|add|remove, mac?, ip?}
                     vendor static-lease path: dhcp_reservation UCI ->
                     smartip_add_reservation_list -> static_lease lines
                     in /tmp/udhcpd_lan.conf + the smartip notify
   openvpn           {node, command=status|regen|enable|disable|
                     client_config}
                     vendor OpenVPN server: build-ovpn-crt/EasyRSA3 cert
                     pipeline + arrange into /etc/openvpn (ramfs — /data
                     copy is the durable one) + stock init + the
                     deco-openvpn firewall accept rule (docs/openvpn-re.md)

The radio trial saves the current UCI values, applies, verifies the live
chanspec, holds, restores and verifies the restore. Client blocking is a
runtime wl MAC deny (until a radio reload or reboot); SSID toggles change the
vendor config and run `wifi reload`, so they reset the radios.

`radio_apply` is the manual-control path: it applies channel/width/power
(numeric power accepted) and optionally the regulatory country in the same
reload, and KEEPS the change — verified against the live chanspec, with the
previous values reported for rollback. `radio_country` changes only the
country and reports the driver readback (`wl country`). Both reload the
radios (~20 s outage) like the trial.

`radio_knobs` applies the UCI knobs the Deco app never exposes (isolation,
OFDMA, TxBF, DBDC, beacon interval, the 5 GHz DFS block list — the
2026-12-08 capability crawl) through the same detached-reload path, and is
Experimental until proven under a controlled test.
"""
import argparse
from contextlib import contextmanager
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deco_device as device
from deco_device import DeviceError, DeviceUnavailable

NODES_FILE = "/etc/deco-monitor/nodes.json"
DEFAULT_SOCKET = "/run/deco-control/control.sock"
MAX_REQUEST = 8192
MAX_HOLD = 300
RELOAD_RC_FILE = "/tmp/.deco_ctl_reload_rc"
RELOAD_LOG = "/tmp/.deco_bench_reload"
RELOAD_TIMEOUT = 45  # the same bound the vendor apply path uses
RELOAD_WAIT_STEPS = 10    # sleeps per device-side wait window
RELOAD_WAIT_SECONDS = 5   # ~50 s per window — under the CGI kill bound
RELOAD_WAIT_TRIES = 8     # repeat wait windows when the reload lags
ALL_VAPS = ("wl22", "wl02", "wl11", "wl23", "wl03", "wl12", "wl26", "wl06")
IOT_VAPS = {"2.4": "wl26", "5": "wl06"}
SECTION_FOR_ROLE = {"main": "ap", "guest": "guest"}
BAND_KEY = {"2.4": "2g", "5": "5g", "6": "6g"}
_action_lock = threading.Lock()


class ActionError(Exception):
    pass


def load_nodes():
    try:
        with open(NODES_FILE, encoding="utf-8") as fh:
            contents = json.load(fh)
    except OSError as exc:
        raise ActionError("node inventory unavailable: %s" % exc)
    entries = contents.get("nodes") if isinstance(contents, dict) else contents
    if not isinstance(entries, list):
        raise ActionError("node inventory is malformed")
    nodes = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") and entry.get("address"):
            nodes[str(entry["name"])] = str(entry["address"])
    return nodes


@contextmanager
def open_transport(host):
    """Root key first, password only when the key channel cannot be opened.

    The fallback is decided at connect time, never after a request body has
    started: a partial write must not be retried on a second session.
    """
    transport = device.RootTransport(host=host)
    try:
        transport.__enter__()
    except DeviceUnavailable:
        transport = device.PasswordTransport(host=host)
        transport.__enter__()
    try:
        yield transport
    finally:
        transport.__exit__(None, None, None)


def normalise_mac(value):
    mac = (value or "").strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", mac):
        raise ActionError("invalid MAC address")
    return mac


def bounded_int(value, low, high, label):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ActionError("%s must be a number" % label)
    if not low <= number <= high:
        raise ActionError("%s must be between %d and %d" % (label, low, high))
    return number


def radio_restore_script(dev, channel, htmode, power):
    def value(item):
        return "0" if item in (None, "") else str(item)

    return (
        f"uci set wireless.{dev}.channel='{value(channel)}'\n"
        f"uci set wireless.{dev}.htmode='{value(htmode)}'\n"
        f"uci set wireless.{dev}.txpower='{value(power)}'\n"
        "uci commit wireless\n"
        "timeout -t 45 wifi reload >/tmp/.deco_ctl_reload 2>&1\n"
        'echo "RELOAD|$?"\n'
        "rm -f /tmp/.deco_ctl_reload\n"
    )


def action_node_reboot(host, request):
    with open_transport(host) as transport:
        transport.run("(sleep 1; reboot) >/dev/null 2>&1 &\n", timeout=25)
    return {"reboot": "requested", "node": request["node"]}


def action_client_block(host, request):
    mac = normalise_mac(request.get("mac"))
    with open_transport(host) as transport:
        data = device.parse_clients(transport.run(device.CLIENTS_SCRIPT, timeout=60))
        client = next((item for item in data["clients"] if item["mac"] == mac), None)
        if client is None:
            raise ActionError("that client is not associated")
        if client["vap"] not in ALL_VAPS:
            raise ActionError("the device reported an unknown client interface")
        lines = []
        for vap in ALL_VAPS:
            lines += [f"wl -i {vap} macmode 1", f"wl -i {vap} mac {mac}"]
        lines.append(f"wl -i {client['vap']} deauthenticate {mac}")
        transport.run("\n".join(lines) + "\n", timeout=40)
    return {
        "blocked": True, "mac": mac, "band": client["band"],
        "note": "Runtime block until the radios reload or the node reboots.",
    }


def action_client_unblock(host, request):
    mac = normalise_mac(request.get("mac"))
    with open_transport(host) as transport:
        transport.run(
            "for v in " + " ".join(ALL_VAPS) + "; do "
            "wl -i $v macmode 1; wl -i $v mac none; done\n",
            timeout=40,
        )
    return {"blocked": False, "mac": mac}


def action_radio_trial(host, request):
    band = request.get("band")
    if band not in device.BANDS:
        raise ActionError("band must be 2.4, 5 or 6")
    width = bounded_int(request.get("width"), 20, 160, "width")
    if width not in (20, 40, 80, 160):
        raise ActionError("width must be 20, 40, 80 or 160")
    channel = bounded_int(request.get("channel"), 1, 233, "channel")
    power = request.get("power")
    if power not in device.TRIAL_POWERS:
        raise ActionError("power must be low, middle or high")
    hold = bounded_int(request.get("hold", 45), 10, MAX_HOLD, "hold")
    dev = device.BANDS[band]["dev"]

    with open_transport(host) as transport:
        before = device.parse_status(
            run_with_retry(transport, device.STATUS_SCRIPT, 90))
        entry = before["bands"].get(band) or {}
        supported = (entry.get("live") or {}).get("supported") or []
        if [channel, width] not in supported:
            raise ActionError("the device does not offer %d MHz on channel %d" % (width, channel))
        uci = entry.get("uci") or {}
        original = {key: uci.get(key) for key in ("channel", "htmode", "txpower")}
        for key, pattern in (("channel", r"\d{1,3}"), ("htmode", r"[A-Z]+\d+"),
                             ("txpower", r"(?:low|middle|high|\d{1,3})")):
            value = original[key]
            if value not in (None, "") and not re.fullmatch(pattern, str(value)):
                raise ActionError(
                    "the device reported an unexpected %s value (%r); refusing to "
                    "run a trial that may not be restorable" % (key, value))
        restored = False
        restore_note = None
        error = None
        live = {}

        def read_status(source):
            return device.parse_status(source.run(device.STATUS_SCRIPT, timeout=90))

        try:
            reload_status = device.reload_code(
                transport.run(device.apply_script(band, channel, "HT%d" % width, power),
                              timeout=120))
            applied_status = read_status(transport)
            live = ((applied_status["bands"].get(band) or {}).get("live") or {})
            if reload_status != 0:
                raise ActionError("wifi reload returned %s" % reload_status)
            if not device.chanspec_matches(live.get("chanspec"), channel, width):
                raise ActionError("the live chanspec did not move to %d/%d"
                                  % (channel, width))
            time.sleep(hold)
        except Exception as exc:  # restore below, then re-raise
            error = exc
        finally:
            restore_script = radio_restore_script(
                dev, original["channel"], original["htmode"], original["txpower"])
            try:
                try:
                    transport.run(restore_script, timeout=120)
                except Exception:
                    # A broken session must not strand the radio on the trial
                    # channel: reopen and restore on a fresh one.
                    with open_transport(host) as recovery:
                        recovery.run(restore_script, timeout=120)
                try:
                    final = read_status(transport)
                except Exception:
                    with open_transport(host) as recovery:
                        final = read_status(recovery)
            except Exception as exc:
                restore_note = ("the previous settings could not be restored: %s"
                                % exc)
            else:
                final_uci = (final["bands"].get(band) or {}).get("uci") or {}
                restored = all(str(final_uci.get(key) or "") == str(original.get(key) or "")
                               for key in original)
                if not restored:
                    restore_note = "the restore readback differs; check the node"
        if restore_note is not None:
            raise ActionError(
                "radio trial on %s GHz channel %d/%d (hold %ds) %s"
                % (band, channel, width, hold, restore_note)) from error
        if error is not None:
            raise error
    return {
        "trial": "restored",
        "band": band, "channel": channel, "width": width, "power": power,
        "hold_seconds": hold, "before": original,
        "applied_chanspec": live.get("chanspec"), "restored": restored,
        "note": "The trial restored the previous UCI values.",
    }


def readback_script(dev, vap, core):
    """Config/live readback lines appended to an apply script."""
    return (
        f'echo "CCI|$(uci -q get wireless.{dev}.country)"\n'
        f'echo "LIVE|$(timeout -t 5 wl -i {vap} country 2>/dev/null | head -1)"\n'
        f'echo "NVRAM|$(nvram get {core}_country_code 2>/dev/null)"\n'
    )


def country_dance(vap, country):
    """The proven live-apply path: wl down + IMMEDIATE country set.

    The vendor stack re-ups the VAP within ~2 s, so the setter must run in
    the same breath as `down` — no sleep between (verified in field testing
    2026-12-06: DE -> US live, 5 GHz chanspecs 33 -> 90; with a 2 s sleep
    the setter hit "wl: Not down" every time).
    """
    return (
        f"wl -i {vap} down\n"
        f"wl -i {vap} country '{country}'\n"
        'echo "SET_RC|$?"\n'
    )


def tagged(output, tag):
    match = re.search(r"^%s\|(.*)$" % tag, output, re.MULTILINE)
    return match.group(1).strip() if match else None


def run_with_retry(transport, script, timeout, tries=3, delay=4):
    """Retry a short script across transient refused-CGI windows.

    uhttpd on busy production nodes restarts/flaps under CGI load, so a
    single trigger can meet `Connection refused` while the very next one
    succeeds. Every script here stays short (< ~55 s device-side).
    """
    last = None
    for _ in range(tries):
        try:
            return transport.run(script, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(delay)
    raise last


def apply_with_reload(transport, setup_lines):
    """Commit the UCI setup, fire the detached reload, wait for its rc.

    The reload runs backgrounded on the device and is polled through short
    cache-exec triggers: `wifi reload` on busy production nodes blocks for
    minutes (the 45 s TERM bound does not reap its children), and uhttpd
    serialises CGIs (-A 1), so any single blocking trigger overruns its
    budget. The vendor's reload path re-syncs UCI from the running driver
    WITHOUT committing (field testing 2026-12-07: a clean reload left
    channel='48' as a delta), so the config is committed once more after a
    clean reload — the sweep keeps the pending-changes gate in
    verify_applied honest. Returns the reload exit status.
    """
    setup = "".join(setup_lines)
    setup += "uci commit wireless\n"
    setup += "rm -f %s\n" % RELOAD_RC_FILE
    # Fully detach the reload from the CGI pipe: a backgrounded child
    # holding the inherited stdout fd keeps uhttpd waiting for pipe EOF,
    # so the response lands minutes late and every trigger times out
    # (found in field testing 2026-12-07 morning).
    setup += ("(timeout -t %d wifi reload >%s 2>&1; "
              "echo $? > %s) >/dev/null 2>&1 &\n"
              % (RELOAD_TIMEOUT, RELOAD_LOG, RELOAD_RC_FILE))
    setup += 'echo "BG|fired"\n'
    # One device-side wait window per trigger (~50 s, under the CGI kill
    # bound); RC_WAIT repeats it. Observed reload times in field testing:
    # ~2.2 min clean, ~6 min under stacked churn (2026-12-07); 9 windows
    # x 50 s ~ 7.5 min of coverage.
    wait = ('for i in $(seq 1 %d); do [ -f %s ] && break; sleep %d; done\n'
            'if [ -f %s ]; then echo "RC|$(cat %s)"; '
            "else echo RC_WAIT; fi\n"
            % (RELOAD_WAIT_STEPS, RELOAD_RC_FILE, RELOAD_WAIT_SECONDS,
               RELOAD_RC_FILE, RELOAD_RC_FILE))
    output = run_with_retry(transport, setup + wait, 150)
    if tagged(output, "BG") != "fired":
        raise ActionError("the background reload did not start")
    value = tagged(output, "RC")
    for _ in range(RELOAD_WAIT_TRIES):
        if value is not None:
            break
        value = tagged(run_with_retry(transport, wait, 150), "RC")
    if value is None:
        raise ActionError(
            "wifi reload did not finish within ~%ds"
            % ((RELOAD_WAIT_TRIES + 1) * RELOAD_WAIT_STEPS
               * RELOAD_WAIT_SECONDS))
    try:
        reload_status = int(value)
    except ValueError:
        raise ActionError("the reload reported %r" % value)
    if reload_status != 0:
        raise ActionError("wifi reload returned %s" % reload_status)
    sweep = run_with_retry(
        transport, "uci commit wireless\necho \"COMMIT|$?\"\n", 60)
    if tagged(sweep, "COMMIT") != "0":
        raise ActionError("uci commit after the reload failed")
    return reload_status


def action_radio_apply(host, request):
    """Apply channel/width/power (and optionally country) and KEEP them.

    Verified end-to-end in field testing 2026-12-06: DE -> US live,
    5 GHz chanspecs 33 -> 90. The reload itself lives in apply_with_reload.
    """
    band = request.get("band")
    if band not in device.BANDS:
        raise ActionError("band must be 2.4, 5 or 6")
    width = bounded_int(request.get("width"), 20, 160, "width")
    if width not in (20, 40, 80, 160):
        raise ActionError("width must be 20, 40, 80 or 160")
    channel = bounded_int(request.get("channel"), 1, 233, "channel")
    power = str(request.get("power") or "").strip()
    if power not in device.TRIAL_POWERS and not re.fullmatch(r"\d{1,3}", power):
        raise ActionError("power must be low, middle, high or a number")
    country = str(request.get("country") or "").strip().upper()
    if country and not re.fullmatch(r"[A-Z]{2}", country):
        raise ActionError("country must be a 2-letter code")
    dev = device.BANDS[band]["dev"]
    vap = device.BANDS[band]["vap"]

    with open_transport(host) as transport:
        before = device.parse_status(
            run_with_retry(transport, device.STATUS_SCRIPT, 90))
        entry = before["bands"].get(band) or {}
        supported = (entry.get("live") or {}).get("supported") or []
        if [channel, width] not in supported:
            raise ActionError(
                "the device does not offer %d MHz on channel %d" % (width, channel))
        original = {key: (entry.get("uci") or {}).get(key)
                    for key in ("channel", "htmode", "txpower", "country")}
        setup_lines = [
            "uci set wireless.%s.channel='%s'\n" % (dev, channel),
            "uci set wireless.%s.htmode='HT%s'\n" % (dev, width),
            "uci set wireless.%s.txpower='%s'\n" % (dev, power),
        ]
        if country:
            setup_lines.append(
                "uci set wireless.%s.country='%s'\n" % (dev, country))
        reload_status = apply_with_reload(transport, setup_lines)
        finish = ""
        if country:
            finish = (country_dance(vap, country)
                      + "sleep 3\nwl -i %s up\n" % vap)
        output = run_with_retry(
            transport, finish + readback_script(dev, vap, vap[:3]), 120)
        after = device.parse_status(
            run_with_retry(transport, device.STATUS_SCRIPT, 90))
        device.verify_applied(after, band, channel, width, power)
    final = (after["bands"].get(band) or {}).get("uci") or {}
    return {
        "applied": True, "band": band, "channel": channel, "width": width,
        "power": power, "country": country or None,
        "before": original,
        "after": {key: final.get(key)
                  for key in ("channel", "htmode", "txpower", "country")},
        "applied_chanspec": (
            (after["bands"].get(band) or {}).get("live") or {}).get("chanspec"),
        "country_stored": tagged(output, "CCI"),
        "country_live": tagged(output, "LIVE"),
        "country_nvram": tagged(output, "NVRAM"),
        "set_rc": tagged(output, "SET_RC"),
        "reload": reload_status,
        "note": "Kept until the vendor restores its own config (reboot/"
                "resync) or auto-channel retunes; every radio on the node "
                "reloaded (~20 s outage). To roll back, apply the `before` "
                "values with the same action.",
    }


def action_radio_country(host, request):
    """Set the regulatory country for one band; wl applies it live."""
    band = request.get("band")
    if band not in device.BANDS:
        raise ActionError("band must be 2.4, 5 or 6")
    country = str(request.get("country") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ActionError("country must be a 2-letter code")
    dev = device.BANDS[band]["dev"]
    vap = device.BANDS[band]["vap"]
    with open_transport(host) as transport:
        before = device.parse_status(
            run_with_retry(transport, device.STATUS_SCRIPT, 90))
        entry = before["bands"].get(band) or {}
        original = (entry.get("uci") or {}).get("country")
        script = (
            "uci set wireless.%s.country='%s'\nuci commit wireless\n" % (dev, country)
            + country_dance(vap, country)
            + "sleep 3\nwl -i %s up\n" % vap
            + readback_script(dev, vap, vap[:3])
        )
        output = run_with_retry(transport, script, 120)
    return {
        "applied": True, "band": band, "country": country,
        "before": original,
        "set_rc": tagged(output, "SET_RC"),
        "stored": tagged(output, "CCI"),
        "live": tagged(output, "LIVE"),
        "nvram": tagged(output, "NVRAM"),
        "note": "uci+commit is the config layer (the vendor reload syncs it "
                "to nvram); the wl setter applies it live — down plus an "
                "immediate set beats the vendor re-up. The driver keeps the "
                "country until the next radio re-init; the vendor restores "
                "its own on reload/reboot, so re-apply from here after those.",
    }


KNOB_BOOLS = ("isolate", "ofdma_on", "txbf_on", "dbdc_enable")
# The vendor stores isolate as the words on/off (live readback on all four
# production nodes, 2026-12-08); the other bools are 1/0.
KNOB_WORD_BOOLS = ("isolate",)
KNOB_RANGE = {"beacon_int": (20, 1000)}
KNOB_DFS_RE = re.compile(r"[0-9,\- ]{1,64}")


def knob_value(key, value, band):
    """Validate one requested knob; None (or empty) means keep it."""
    if not isinstance(key, str) or key not in device.RADIO_KNOBS:
        raise ActionError("unknown radio knob %r" % (key,))
    if key == "blockdfslist" and band != "5":
        raise ActionError("blocked DFS channels exist on the 5 GHz band only")
    if value is None:
        return None
    if isinstance(value, bool):
        value = "on" if value else "off"
    text = str(value).strip()
    if not text:
        return None
    if key in KNOB_BOOLS:
        lowered = text.lower()
        if lowered not in ("on", "off", "1", "0"):
            raise ActionError("%s must be on or off" % key)
        truthy = lowered in ("on", "1")
        if key in KNOB_WORD_BOOLS:
            return "on" if truthy else "off"
        return "1" if truthy else "0"
    if key in KNOB_RANGE:
        low, high = KNOB_RANGE[key]
        return str(bounded_int(text, low, high, key))
    if key == "blockdfslist":
        if not KNOB_DFS_RE.fullmatch(text):
            raise ActionError(
                "blockdfslist must list channels or ranges, e.g. '52-64'")
        return text
    raise ActionError("knob %r is not settable" % key)


def knob_readback(output):
    """Parse the KNOB|key|value stored-value lines of an apply script."""
    result = {}
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("KNOB|"):
            _, key, value = line.split("|", 2)
            result[key] = value.strip()
    return result


def action_radio_knobs(host, request):
    """Apply UCI knobs the Deco app never exposes, and KEEP them.

    The knobs come from the 2026-12-08 capability crawl (the UCI wireless
    schema): client isolation, OFDMA, TxBF, DBDC, the beacon interval and
    the 5 GHz DFS block list. The apply path is radio_apply's — UCI +
    commit + the detached `wifi reload` — then a stored-value readback; a
    readback that differs from the request means the vendor re-sync overw
    re it, and the action fails loudly. Experimental until proven under a
    controlled test.
    """
    band = request.get("band")
    if band not in device.BANDS:
        raise ActionError("band must be 2.4, 5 or 6")
    knobs_in = request.get("knobs")
    if not isinstance(knobs_in, dict):
        raise ActionError("knobs must be an object of knob names to values")
    if len(knobs_in) > len(device.RADIO_KNOBS):
        raise ActionError("too many knobs in one request")
    dev = device.BANDS[band]["dev"]
    wanted = {}
    for key, value in knobs_in.items():
        normalized = knob_value(key, value, band)
        if normalized is not None:
            wanted[key] = normalized
    if not wanted:
        raise ActionError("no knob values to apply")

    with open_transport(host) as transport:
        before = device.parse_status(
            run_with_retry(transport, device.STATUS_SCRIPT, 90))
        before_uci = (before["bands"].get(band) or {}).get("uci") or {}
        before = {key: before_uci.get(key) for key in wanted}
        reload_status = apply_with_reload(
            transport,
            ["uci set wireless.%s.%s='%s'\n" % (dev, key, value)
             for key, value in wanted.items()])
        readback = "".join(
            'echo "KNOB|%s|$(uci -q get wireless.%s.%s)"\n' % (key, dev, key)
            for key in wanted)
        output = run_with_retry(transport, readback, 60)
        after = knob_readback(output)
        drifted = [(key, wanted[key], after.get(key))
                   for key in wanted if after.get(key) != wanted[key]]
        if drifted:
            raise ActionError(
                "the stored knob values drifted after the reload: %s"
                % ", ".join("%s wants %r, stored %r" % item
                            for item in drifted))
    return {
        "applied": True, "band": band, "experimental": True,
        "knobs": wanted, "before": before, "after": after,
        "reload": reload_status,
        "note": "Kept until the vendor restores its own config (reboot/"
                "resync) or auto-channel retunes; every radio on the node "
                "reloaded (~20 s outage). The readback is the stored UCI "
                "value; the driver picks the knobs up on the reload.",
    }


def action_ssid_toggle(host, request):
    role = request.get("role")
    band = request.get("band")
    enabled = bool(request.get("enabled"))
    if band not in BAND_KEY:
        raise ActionError("band must be 2.4, 5 or 6")
    if role not in ("main", "guest", "iot"):
        raise ActionError("role must be main, guest or iot")
    flag = 1 if enabled else 0

    if role == "iot":
        vap = IOT_VAPS.get(band)
        if not vap:
            raise ActionError("IoT has no %s GHz network" % band)
        lines = [f"uci set wireless.{vap}.disabled='{0 if enabled else 1}'",
                 "uci commit wireless"]
        verify = f"uci -q get wireless.{vap}.disabled"
    elif role in SECTION_FOR_ROLE:
        section = SECTION_FOR_ROLE[role]
        lines = [f"uci set wifi.{section}.enable_{BAND_KEY[band]}='{flag}'"]
        if enabled:
            lines.append(f"uci set wifi.{section}.enable='1'")
        lines.append("uci commit wifi")
        verify = f"uci -q get wifi.{section}.enable_{BAND_KEY[band]}"
    else:
        raise ActionError("unsupported role")

    with open_transport(host) as transport:
        script = ("\n".join(lines) + "\n"
                  "timeout -t 45 wifi reload >/tmp/.deco_ctl_reload 2>&1\n"
                  'echo "RELOAD|$?"\n'
                  f'echo "VALUE|$({verify})"\n'
                  "rm -f /tmp/.deco_ctl_reload\n")
        output = run_with_retry(transport, script, 120)
        reload_match = re.search(r"^RELOAD\|(-?\d+)$", output, re.MULTILINE)
        value_match = re.search(r"^VALUE\|(.*)$", output, re.MULTILINE)
        reload_code = int(reload_match.group(1)) if reload_match else None
        return {
            "experimental": True,
            "role": role, "band": band, "enabled": enabled,
            "readback": value_match.group(1).strip() if value_match else None,
            "reload": reload_code,
            "note": "Experimental: the vendor apply path is not verified. "
                    "A wifi reload resets the radios.",
        }


LED_NAMES = ("green", "red", "blue", "colorful")


def action_led_set(host, request):
    """Drive one node LED through sysfs — the reliable path.

    The vendor `leds` daemon is event-driven (conn-indicator) and the
    factory /etc/config/leds ships enable='off'; a direct sysfs write
    lights the LED instantly (docs/custom-firmware.md, EXPLAINED
    2026-12-06). Transient: the next boot re-drives it from the
    factory config / rc.local time-guard.
    """
    led = request.get("led")
    if led not in LED_NAMES:
        raise ActionError("led must be green, red, blue or colorful")
    try:
        brightness = int(request.get("brightness"))
    except (TypeError, ValueError):
        raise ActionError("brightness must be an integer 0-255")
    if not 0 <= brightness <= 255:
        raise ActionError("brightness must be 0-255")
    path = "/sys/class/leds/%s/brightness" % led
    with open_transport(host) as transport:
        script = (
            'echo "%d" > %s\n'
            'echo "SET_RC|$?"\n'
            'echo "VALUE|$(cat %s)"\n' % (brightness, path, path)
        )
        output = run_with_retry(transport, script, 30)
        set_match = re.search(r"^SET_RC\|(-?\d+)$", output, re.MULTILINE)
        value_match = re.search(r"^VALUE\|(.*)$", output, re.MULTILINE)
        set_rc = int(set_match.group(1)) if set_match else None
        return {
            "experimental": True,
            "led": led,
            "brightness": brightness,
            "set_rc": set_rc,
            "readback": value_match.group(1).strip() if value_match else None,
            "note": "sysfs write; transient until the next boot (the "
                    "vendor leds daemon / rc.local may re-drive it).",
        }


# --- WireGuard server (runtime, experimental) ------------------------------
#
# The 2026-12-08 runtime proof (docs/release-features.md, WG item 1) fixed
# the rule set and the gotchas: the vendor zone INPUT drops INNER wg0
# traffic (one accept rule fixes it), FORWARD needs the wg0->LAN accept,
# LAN access needs MASQUERADE, ip_forward is already 1 on satellites, and
# manual `wg set` does not manage routes. State lives in RAM (/tmp +
# netfilter + the link) and is gone at reboot; persistence ships with the
# v3.4 service recipe. LAN-first: internet-side exposure is a separate,
# security-reviewed phase and is never configured here.

WG_IFACE = "wg0"
WG_KEY = "/tmp/wg-server-key"
WG_PUB = "/tmp/wg-server-pub"
WG_PEERS = "/tmp/wg-peers.list"
WG_CONF = "/tmp/wg-server.conf"
WG_PARAMS = "/tmp/wg-server-params"
WG_DEFAULT_PORT = 51820
WG_DEFAULT_TUNNEL = "10.88.0.0/24"
WG_NOTE = ("runtime-only: interface, keys, peer list and firewall rules "
           "live in RAM and vanish at reboot (persistence ships with the "
           "v3.4 service). LAN-first: no internet exposure is configured "
           "or implied.")


def wg_key(value, label):
    key = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", key):
        raise ActionError("%s must be a base64 WireGuard key (44 chars)" % label)
    return key


def wg_tunnel_net(value):
    try:
        net = ipaddress.ip_network(value, strict=False)
    except ValueError:
        raise ActionError("tunnel_net must be CIDR notation, e.g. 10.88.0.0/24")
    if net.version != 4 or not net.is_private or not 24 <= net.prefixlen <= 28:
        raise ActionError("tunnel_net must be a private IPv4 CIDR between /24 and /28")
    return net


def wg_markers(output):
    """MARK|value lines from a device script (wg show output has no pipes)."""
    found = {}
    for line in output.splitlines():
        key, sep, value = line.partition("|")
        if sep and key.isupper():
            found[key] = value.strip()
    return found


def wg_parse_show(output):
    """Parse `wg show <iface>` into {public_key, port, peers:[...]}."""
    info = {"public_key": None, "port": None, "peers": []}
    current = None
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("public key: "):
            info["public_key"] = stripped.split(": ", 1)[1]
        elif stripped.startswith("listening port: "):
            try:
                info["port"] = int(stripped.split(": ", 1)[1])
            except ValueError:
                pass
        elif stripped.startswith("peer: "):
            current = {"public_key": stripped.split(": ", 1)[1],
                       "endpoint": None, "allowed_ips": None,
                       "latest_handshake": None, "transfer": None}
            info["peers"].append(current)
        elif current is not None:
            for field, key in (("endpoint", "endpoint"),
                               ("allowed ips", "allowed_ips"),
                               ("latest handshake", "latest_handshake"),
                               ("transfer", "transfer")):
                if stripped.startswith(field + ": "):
                    current[key] = stripped.split(": ", 1)[1]
    return info


def wg_conf_rewrite(src=None):
    """Shell snippet: regenerate /tmp/wg-server.conf from a peer list.

    Peer list lines are `pubkey|allowed-ips|psk-file` (psk-file may be
    empty). The conf is the setconf/syncconf format — NOT wg-quick (no
    Address/DNS keys; the address is assigned with `ip addr add` at
    start). PresharedKey carries the KEY ITSELF: the config format
    wants base64, not a path (wg(8) 1.0.20210914 — the file-path form
    belongs to the `wg set` subcommand). The psk file on the device is
    the durable copy. Peers are applied with `wg syncconf` so existing
    sessions survive peer changes.
    """
    source = src or WG_PEERS
    # A SUBSHELL: the read-loop variables must not clobber the caller's
    # PUB/ALLOWED/PSKFILE (busybox read clears them at EOF).
    return "\n".join([
        "(",
        '  echo "[Interface]"',
        '  echo "PrivateKey = $(cat %s)"' % WG_KEY,
        '  echo "ListenPort = $(cut -d\'|\' -f3 %s)"' % WG_PARAMS,
        '  while IFS=\'|\' read -r PUB ALLOWED PSKFILE; do',
        '    [ -n "$PUB" ] || continue',
        '    echo "[Peer]"',
        '    echo "PublicKey = $PUB"',
        '    echo "AllowedIPs = $ALLOWED"',
        '    [ -n "$PSKFILE" ] && [ -s "$PSKFILE" ] && echo "PresharedKey = $(cat \"$PSKFILE\")"',
        "  done < %s" % source,
        ") > %s" % WG_CONF,
        "chmod 600 %s" % WG_CONF,
    ])


def wg_auto_ip_script():
    """Shell snippet: NEXT_IP = the first free client address in the
    tunnel net (read from the params file; /24../28 nets only)."""
    return [
        "NET=$(cut -d'|' -f1 %s 2>/dev/null)" % WG_PARAMS,
        "PREFIX=${NET#*/}",
        "BASE=$(printf '%s' \"${NET%%/*}\" | awk -F. '{print $1\".\"$2\".\"$3}')",
        "LAST=$(( (1 << (32 - PREFIX)) - 2 ))",
        "N=2",
        'NEXT_IP=""',
        "while [ $N -le $LAST ]; do",
        '  CAND="$BASE.$N"',
        "  grep -q \"$CAND/\" %s 2>/dev/null || { NEXT_IP=$CAND; break; }" % WG_PEERS,
        "  N=$((N+1))",
        "done",
        '[ -n "$NEXT_IP" ] || { echo "AUTO_RC|130"; echo "AUTO_ERR|tunnel is full"; }',
    ]


def action_wg_server(host, request):
    """Manage a runtime WireGuard server on a node (experimental).

    Commands (request["command"]):
      status
      start         {port?, tunnel_net?}
      stop
      add_peer      {public_key, allowed_ips?, preshared?}
      remove_peer   {public_key}
      client_config {allowed_lan?} — generates a client keypair on the
                    device, adds it as a peer, and returns the client
                    config once (the private key is NOT stored)

    `preshared` is absent, "generate", or a pasted base64 key.
    `allowed_ips` is a CIDR list (comma-separated string or list); the
    default auto-assigns the next free /32 in the tunnel net.
    """
    command = request.get("command")
    if command not in ("status", "start", "stop", "add_peer",
                       "remove_peer", "client_config"):
        raise ActionError("command must be status, start, stop, add_peer, "
                          "remove_peer or client_config")

    if command in ("add_peer", "remove_peer"):
        pub = wg_key(request.get("public_key"), "public_key")
    allowed_ips = None
    if command == "add_peer":
        raw = request.get("allowed_ips")
        if isinstance(raw, (list, tuple)):
            raw = ",".join(str(item) for item in raw)
        if raw:
            nets = []
            for item in str(raw).split(","):
                item = item.strip()
                try:
                    nets.append(str(ipaddress.ip_network(item, strict=False)))
                except ValueError:
                    raise ActionError("allowed_ips entries must be CIDR, e.g. 10.88.0.2/32")
            allowed_ips = ",".join(nets)
    preshared = None
    if command == "add_peer":
        preshared = request.get("preshared")
        if preshared not in (None, "", "generate"):
            preshared = wg_key(str(preshared), "preshared key")
    port = None
    net = None
    if command == "start":
        port = bounded_int(request.get("port", WG_DEFAULT_PORT), 1024, 65535, "port")
        net = wg_tunnel_net(str(request.get("tunnel_net", WG_DEFAULT_TUNNEL)))
    allowed_lan = True
    if command == "client_config":
        allowed_lan = bool(request.get("allowed_lan", True))

    timeouts = {"status": 25, "start": 60, "stop": 30,
                "add_peer": 30, "remove_peer": 25, "client_config": 35}
    lines = []
    if command == "status":
        lines += [
            'echo "IFACE|$(ip link show %s >/dev/null 2>&1 && echo up || echo absent)"' % WG_IFACE,
            'wg --version >/dev/null 2>&1 && echo "TOOL|yes" || echo "TOOL|no"',
            '[ -e /dev/net/tun ] && echo "TUN|yes" || echo "TUN|no"',
            'grep -q "^wireguard " /proc/modules 2>/dev/null && echo "MODULE|yes" || echo "MODULE|no"',
            'echo "PARAMS|$(cat %s 2>/dev/null)"' % WG_PARAMS,
            "NET=$(cut -d'|' -f1 %s 2>/dev/null)" % WG_PARAMS,
            "LAN_IF=$(cut -d'|' -f2 %s 2>/dev/null)" % WG_PARAMS,
            'if [ -n "$NET" ] && [ -n "$LAN_IF" ]; then',
            '  iptables -C INPUT -i %s -j ACCEPT >/dev/null 2>&1 && echo "RULE_INPUT|yes" || echo "RULE_INPUT|no"' % WG_IFACE,
            '  iptables -C FORWARD -i %s -o "$LAN_IF" -s "$NET" -j ACCEPT >/dev/null 2>&1 && echo "RULE_FORWARD|yes" || echo "RULE_FORWARD|no"' % WG_IFACE,
            '  iptables -t nat -C POSTROUTING -s "$NET" -o "$LAN_IF" -j MASQUERADE >/dev/null 2>&1 && echo "RULE_NAT|yes" || echo "RULE_NAT|no"',
            "fi",
            'echo "SHOW_BEGIN"',
            'wg show %s 2>/dev/null' % WG_IFACE,
            'echo "SHOW_END"',
        ]
    elif command == "start":
        server_ip = str(net.network_address + 1)
        lines += [
            "LAN_IF=$(ip -o -4 addr show 2>/dev/null | awk -v ip='%s' '$4 ~ (\"^\" ip \"/\") {print $2; exit}')" % host,
            '[ -n "$LAN_IF" ] || LAN_IF=br-lan',
            'echo "LAN_IF|$LAN_IF"',
            "if ! ip link show %s >/dev/null 2>&1; then" % WG_IFACE,
            "  ip link add %s type wireguard || { echo 'START_RC|110'; echo 'START_ERR|ip link add failed'; exit 0; }" % WG_IFACE,
            "fi",
            "ip addr add %s/%d dev %s 2>/dev/null" % (server_ip, net.prefixlen, WG_IFACE),
            "[ -s %s ] || { wg genkey > %s && chmod 600 %s && wg pubkey < %s > %s; }" % (WG_KEY, WG_KEY, WG_KEY, WG_KEY, WG_PUB),
            "[ -s %s ] || { echo 'START_RC|111'; echo 'START_ERR|keygen failed'; exit 0; }" % WG_KEY,
            "[ -f %s ] || : > %s" % (WG_PEERS, WG_PEERS),
            "chmod 600 %s" % WG_PEERS,
            "printf '%%s\\n' \"%s|$LAN_IF|%d\" > %s" % (net, port, WG_PARAMS),
            wg_conf_rewrite(),
            "wg setconf %s %s || { echo 'START_RC|121'; echo 'START_ERR|setconf failed'; exit 0; }" % (WG_IFACE, WG_CONF),
            "ip link set %s up || { echo 'START_RC|122'; echo 'START_ERR|link up failed'; exit 0; }" % WG_IFACE,
            "if [ \"$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null)\" = \"1\" ]; then",
            '  echo "IPFORWARD|already"',
            "else",
            "  sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 && echo 'IPFORWARD|enabled' || echo 'IPFORWARD|failed'",
            "fi",
            "( iptables -C INPUT -i %s -j ACCEPT || iptables -I INPUT 1 -i %s -j ACCEPT ) &&" % (WG_IFACE, WG_IFACE),
            "( iptables -C FORWARD -i %s -o \"$LAN_IF\" -s '%s' -j ACCEPT || iptables -I FORWARD 1 -i %s -o \"$LAN_IF\" -s '%s' -j ACCEPT ) &&" % (WG_IFACE, net, WG_IFACE, net),
            "( iptables -t nat -C POSTROUTING -s '%s' -o \"$LAN_IF\" -j MASQUERADE || iptables -t nat -A POSTROUTING -s '%s' -o \"$LAN_IF\" -j MASQUERADE )" % (net, net),
            'echo "FW_RC|$?"',
            'echo "PUB|$(cat %s 2>/dev/null)"' % WG_PUB,
            'echo "START_RC|0"',
        ]
    elif command == "stop":
        lines += [
            "NET=$(cut -d'|' -f1 %s 2>/dev/null)" % WG_PARAMS,
            "LAN_IF=$(cut -d'|' -f2 %s 2>/dev/null)" % WG_PARAMS,
            "iptables -D INPUT -i %s -j ACCEPT 2>/dev/null" % WG_IFACE,
            'if [ -n "$NET" ] && [ -n "$LAN_IF" ]; then',
            '  iptables -D FORWARD -i %s -o "$LAN_IF" -s "$NET" -j ACCEPT 2>/dev/null' % WG_IFACE,
            '  iptables -t nat -D POSTROUTING -s "$NET" -o "$LAN_IF" -j MASQUERADE 2>/dev/null',
            "fi",
            "ip link del %s 2>/dev/null" % WG_IFACE,
            "rm -f %s %s %s %s %s /tmp/wg-client-key /tmp/wg-client-pub" % (WG_KEY, WG_PUB, WG_CONF, WG_PARAMS, WG_PEERS),
            'rm -f /tmp/wg-peer-psk-*',
            'echo "STOP_RC|0"',
        ]
    elif command == "add_peer":
        psk_setup = []
        if preshared == "generate":
            psk_setup = [
                "PSKFILE=/tmp/wg-peer-psk-$(printf '%%s' '%s' | tr -dc 'A-Za-z0-9' | head -c 8)" % pub,
                "wg genpsk > \"$PSKFILE\" && chmod 600 \"$PSKFILE\" || { echo 'ADD_RC|131'; echo 'ADD_ERR|genpsk failed'; exit 0; }",
                'echo "PSKFILE|$PSKFILE"',
                'echo "PSK|$(cat "$PSKFILE")"',
            ]
        elif preshared:
            psk_setup = [
                "PSKFILE=/tmp/wg-peer-psk-$(printf '%%s' '%s' | tr -dc 'A-Za-z0-9' | head -c 8)" % pub,
                "printf '%%s' '%s' > \"$PSKFILE\" && chmod 600 \"$PSKFILE\"" % preshared,
                'echo "PSKFILE|$PSKFILE"',
            ]
        else:
            psk_setup = ["PSKFILE=''"]
        auto = [] if allowed_ips else wg_auto_ip_script()
        lines += [
            "[ -s %s ] || { echo 'ADD_RC|134'; echo 'ADD_ERR|server not started'; exit 0; }" % WG_PARAMS,
            "PUB='%s'" % pub,
            "ALLOWED='%s'" % (allowed_ips or ""),
        ] + psk_setup + auto + [
            '[ -n "$NEXT_IP" ] && ALLOWED="$NEXT_IP/32"',
            '[ -n "$ALLOWED" ] || exit 0',
            # transactional: the live list changes only after syncconf succeeds
            "cp %s /tmp/wg-peers.new 2>/dev/null || : > /tmp/wg-peers.new" % WG_PEERS,
            "chmod 600 /tmp/wg-peers.new",
            "printf '%s|%s|%s\\n' \"$PUB\" \"$ALLOWED\" \"$PSKFILE\" >> /tmp/wg-peers.new",
            wg_conf_rewrite("/tmp/wg-peers.new"),
            "wg syncconf %s %s || { echo 'ADD_RC|132'; echo 'ADD_ERR|syncconf failed'; rm -f /tmp/wg-peers.new; exit 0; }" % (WG_IFACE, WG_CONF),
            "mv /tmp/wg-peers.new %s" % WG_PEERS,
            'echo "ALLOWED|$ALLOWED"',
            'echo "ADD_RC|0"',
        ]
    elif command == "remove_peer":
        lines += [
            "[ -s %s ] || { echo 'REM_RC|134'; echo 'REM_ERR|server not started'; exit 0; }" % WG_PARAMS,
            "PUB='%s'" % pub,
            'PSKFILE=$(grep "^$PUB|" %s 2>/dev/null | cut -d\'|\' -f3)' % WG_PEERS,
            "grep -v \"^$PUB|\" %s > /tmp/wg-peers.new 2>/dev/null || : > /tmp/wg-peers.new" % WG_PEERS,
            "chmod 600 /tmp/wg-peers.new",
            wg_conf_rewrite("/tmp/wg-peers.new"),
            "wg syncconf %s %s || { echo 'REM_RC|133'; echo 'REM_ERR|syncconf failed'; rm -f /tmp/wg-peers.new; exit 0; }" % (WG_IFACE, WG_CONF),
            "mv /tmp/wg-peers.new %s" % WG_PEERS,
            '[ -n "$PSKFILE" ] && rm -f "$PSKFILE"',
            'echo "REM_RC|0"',
        ]
    elif command == "client_config":
        lines += [
            "[ -s %s ] || { echo 'CFG_RC|140'; echo 'CFG_ERR|server not started'; exit 0; }" % WG_KEY,
            "wg genkey > /tmp/wg-client-key && wg pubkey < /tmp/wg-client-key > /tmp/wg-client-pub || { echo 'CFG_RC|141'; echo 'CFG_ERR|keygen failed'; exit 0; }",
            "PUB=$(cat /tmp/wg-client-pub)",
            "PRIV=$(cat /tmp/wg-client-key)",
        ] + wg_auto_ip_script() + [
            "[ -n \"$NEXT_IP\" ] || exit 0",
            "cp %s /tmp/wg-peers.new 2>/dev/null || : > /tmp/wg-peers.new" % WG_PEERS,
            "chmod 600 /tmp/wg-peers.new",
            "printf '%s|%s/32|\\n' \"$PUB\" \"$NEXT_IP\" >> /tmp/wg-peers.new",
            wg_conf_rewrite("/tmp/wg-peers.new"),
            "wg syncconf %s %s || { echo 'CFG_RC|142'; echo 'CFG_ERR|syncconf failed'; rm -f /tmp/wg-peers.new /tmp/wg-client-key /tmp/wg-client-pub; exit 0; }" % (WG_IFACE, WG_CONF),
            "mv /tmp/wg-peers.new %s" % WG_PEERS,
            "rm -f /tmp/wg-client-key /tmp/wg-client-pub",
            'echo "CLIENT_PUB|$PUB"',
            'echo "CLIENT_PRIV|$PRIV"',
            'echo "CLIENT_IP|$NEXT_IP"',
            'echo "SERVER_PUB|$(cat %s 2>/dev/null)"' % WG_PUB,
            'echo "PARAMS|$(cat %s 2>/dev/null)"' % WG_PARAMS,
            'echo "CFG_RC|0"',
        ]

    with open_transport(host) as transport:
        output = run_with_retry(transport, "\n".join(lines), timeouts[command])

    marks = wg_markers(output)
    if marks.get("START_ERR") or marks.get("ADD_ERR") or marks.get("REM_ERR") or marks.get("CFG_ERR") or marks.get("AUTO_ERR"):
        code = marks.get("START_RC") or marks.get("ADD_RC") or marks.get("REM_RC") or marks.get("CFG_RC") or marks.get("AUTO_RC")
        detail = marks.get("START_ERR") or marks.get("ADD_ERR") or marks.get("REM_ERR") or marks.get("CFG_ERR") or marks.get("AUTO_ERR")
        raise ActionError("device refused (%s): %s" % (code, detail))

    if command == "status":
        show = ""
        grabbing = False
        for line in output.splitlines():
            if line.strip() == "SHOW_BEGIN":
                grabbing = True
                continue
            if line.strip() == "SHOW_END":
                grabbing = False
            if grabbing:
                show += line + "\n"
        parsed = wg_parse_show(show) if marks.get("IFACE") == "up" else None
        params = marks.get("PARAMS", "")
        tunnel, lan_if = (params.split("|") + ["", ""])[:2] if params else ("", "")
        rules = None
        if marks.get("RULE_INPUT"):
            rules = {"input": marks["RULE_INPUT"] == "yes",
                     "forward": marks.get("RULE_FORWARD") == "yes",
                     "nat": marks.get("RULE_NAT") == "yes"}
        return {
            "experimental": True,
            "ready": all(marks.get(k) == "yes" for k in ("TOOL", "TUN", "MODULE")),
            "interface": marks.get("IFACE"),
            "running_port": parsed["port"] if parsed else None,
            "server_public_key": parsed["public_key"] if parsed else None,
            "peers": parsed["peers"] if parsed else [],
            "rules": rules,
            "tunnel_net": tunnel or None,
            "lan_if": lan_if or None,
            "note": WG_NOTE,
        }
    if command == "start":
        return {
            "experimental": True,
            "started": marks.get("START_RC") == "0",
            "interface": WG_IFACE,
            "port": port,
            "tunnel_net": str(net),
            "server_ip": server_ip,
            "lan_if": marks.get("LAN_IF"),
            "server_public_key": marks.get("PUB") or None,
            "ip_forward": marks.get("IPFORWARD"),
            "firewall_rc": marks.get("FW_RC"),
            "note": WG_NOTE,
        }
    if command == "stop":
        return {"experimental": True, "stopped": marks.get("STOP_RC") == "0",
                "note": "interface, keys, peer list and rules removed."}
    if command == "add_peer":
        result = {
            "experimental": True,
            "peer_added": pub[:8],
            "allowed_ips": marks.get("ALLOWED"),
            "sync_applied": marks.get("ADD_RC") == "0",
            "note": WG_NOTE,
        }
        if marks.get("PSK"):
            result["preshared_key"] = marks["PSK"]
            result["preshared_note"] = ("generated once, shown once; stored "
                                        "on the device (RAM, %s) until the "
                                        "peer is removed or it reboots"
                                        % marks.get("PSKFILE"))
        return result
    if command == "remove_peer":
        return {"experimental": True, "peer_removed": pub[:8],
                "sync_applied": marks.get("REM_RC") == "0", "note": WG_NOTE}
    # client_config
    params = marks.get("PARAMS", "")
    fields = (params.split("|") + ["", "", ""])[:3]
    listen_port = fields[2] if len(fields) > 2 and fields[2] else "?"
    lan_subnet = host.rsplit(".", 1)[0] + ".0/24"
    client_ip = marks.get("CLIENT_IP")
    server_ip = None
    if fields[0]:
        try:
            server_ip = str(ipaddress.ip_network(fields[0]).network_address + 1)
        except ValueError:
            server_ip = None
    # The peer's AllowedIPs decide what the CLIENT sends through the
    # tunnel (WireGuard cryptokey routing): client /32 + the server's
    # tunnel IP (so the endpoint answers) + the LAN when allowed.
    allowed = "%s/32" % client_ip
    if server_ip:
        allowed += ",%s/32" % server_ip
    if allowed_lan:
        allowed += ",%s" % lan_subnet
    config = (
        "[Interface]\n"
        "PrivateKey = %s\n"
        "Address = %s/32\n\n"
        "[Peer]\n"
        "PublicKey = %s\n"
        "Endpoint = %s:%s\n"
        "AllowedIPs = %s\n"
        "PersistentKeepalive = 25\n"
        % (marks.get("CLIENT_PRIV"), client_ip, marks.get("SERVER_PUB"),
           host, listen_port, allowed)
    )
    return {
        "experimental": True,
        "client_public_key": marks.get("CLIENT_PUB"),
        "client_private_key": marks.get("CLIENT_PRIV"),
        "private_key_note": ("shown once, NOT stored on the device — copy "
                             "the config now; losing it means generating a "
                             "new client"),
        "client_ip": client_ip,
        "server_public_key": marks.get("SERVER_PUB"),
        "endpoint": "%s:%s" % (host, listen_port),
        "allowed_ips": allowed,
        "lan_access_included": allowed_lan,
        "config": config,
        "client_note": ("same-subnet caveat: if this client sits on the Deco's "
                        "own LAN, wg-quick fails adding the LAN route (File "
                        "exists) — set 'Table = off' under [Interface] and add "
                        "host routes by hand, or connect from off-LAN (phones "
                        "on mobile data are unaffected)."),
        "note": WG_NOTE,
    }


# --- DNS suite (host-local, no node) ---------------------------------------
#
# The DNS suite runs on the console box itself (DecoDash deploy/:
# deco-stubby.service + deco-dnsmasq.service; config in /etc/deco-dns/).
# These actions manage that local stack — no Deco node is involved, so
# handle() dispatches them without the node inventory.

DNS_DIR = "/etc/deco-dns"
DNS_BLOCKLIST = DNS_DIR + "/blocklist.conf"
DNS_STUBBY = DNS_DIR + "/stubby.yml"
DNS_OPTIONS = DNS_DIR + "/dnsmasq.options"
DNS_UPSTREAM = DNS_DIR + "/upstream.json"
DNS_LOG = "/var/log/deco-dnsmasq.log"
DNS_LISTS_DIR = DNS_DIR + "/lists"            # dnsmasq conf-dir: enabled lists
DNS_LISTS_DISABLED = DNS_DIR + "/lists-disabled"
DNS_LISTS_META = DNS_DIR + "/lists.json"      # metadata — NOT inside the conf-dir
DNS_LIST_MAX_BYTES = 20 * 1024 * 1024
DNS_UPSTREAM_DEFAULT = {"mode": "dot", "servers": [
    {"address": "9.9.9.9", "tls_auth_name": "dns.quad9.net", "tls_port": 853},
    {"address": "149.112.112.112", "tls_auth_name": "dns.quad9.net",
     "tls_port": 853}]}
DNS_HOSTNAME_RE = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
DNS_DOMAIN_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}",
    re.IGNORECASE)


def dns_domain(value):
    domain = (value or "").strip().lower().rstrip(".")
    if not DNS_DOMAIN_RE.fullmatch(domain):
        raise ActionError("invalid domain name")
    return domain


def _systemd_unit_state(unit):
    active = subprocess.run(("systemctl", "is-active", unit),
                            capture_output=True, text=True,
                            timeout=15).stdout.strip() or "unknown"
    enabled = subprocess.run(("systemctl", "is-enabled", unit),
                             capture_output=True, text=True,
                             timeout=15).stdout.strip() or "unknown"
    return {"active": active, "enabled": enabled}


def _systemctl_restart(unit):
    proc = subprocess.run(("systemctl", "restart", unit),
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise ActionError("systemctl restart %s failed: %s"
                          % (unit, (proc.stderr or proc.stdout).strip()))


def _blocklist_lines():
    try:
        with open(DNS_BLOCKLIST, encoding="utf-8") as handle:
            return [line.rstrip("\n") for line in handle if line.strip()]
    except OSError:
        return None


def _blocklist_domains(lines=None):
    if lines is None:
        lines = _blocklist_lines()
    domains = []
    for line in lines or []:
        match = re.match(r"address=/([^/]+)/", line)
        if match:
            domains.append(match.group(1).lower())
    return domains


def _recent_blocked(limit=8):
    try:
        with open(DNS_LOG, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    blocked = []
    for line in lines:
        match = re.search(r"config (\S+) is 0\.0\.0\.0", line)
        if match:
            blocked.append(match.group(1).lower())
    return blocked[-limit:]


def _require_dns():
    if not os.path.isdir(DNS_DIR):
        raise ActionError("the DNS suite is not installed on this box "
                          "(run the DecoDash install.sh, see the README)")


def _lists_meta():
    try:
        with open(DNS_LISTS_META, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            return data
    except (OSError, ValueError):
        pass
    return []


def _write_lists_meta(meta):
    with open(DNS_LISTS_META, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, indent=1)
        handle.write("\n")


def normalize_list_text(text):
    """hosts / dnsmasq / bare-domain lines -> unique valid domains (sorted
    input order kept; comments and junk skipped)."""
    domains = []
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        parts = line.split()
        candidate = None
        if line.startswith("address=/"):
            match = re.match(r"address=/([^/]+)/", line)
            candidate = match.group(1) if match else None
        elif len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F.:]+", parts[0]):
            candidate = parts[1]  # hosts format: "0.0.0.0 example.com"
        elif len(parts) == 1:
            candidate = parts[0]  # bare domain per line
        if not candidate:
            continue
        candidate = candidate.lower().strip(".")
        candidate = re.sub(r"^\*\.", "", candidate)
        if candidate and candidate not in seen \
                and DNS_DOMAIN_RE.fullmatch(candidate):
            seen.add(candidate)
            domains.append(candidate)
    return domains


def _fetch_list(url):
    import urllib.request
    request = urllib.request.Request(
        url, headers={"User-Agent": "DecoDash-DNS/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(DNS_LIST_MAX_BYTES + 1)
    if len(data) > DNS_LIST_MAX_BYTES:
        raise ActionError("list is too large (>%d MB)"
                          % (DNS_LIST_MAX_BYTES // (1024 * 1024)))
    return data.decode("utf-8", errors="replace")


def _list_path(name, enabled):
    directory = DNS_LISTS_DIR if enabled else DNS_LISTS_DISABLED
    return os.path.join(directory, name + ".conf")


def _write_list_file(name, domains, enabled=True):
    for directory in (DNS_LISTS_DIR, DNS_LISTS_DISABLED):
        os.makedirs(directory, exist_ok=True)
    for stale in (_list_path(name, True), _list_path(name, False)):
        if os.path.exists(stale):
            os.unlink(stale)
    path = _list_path(name, enabled)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("# DecoDash block list: %s\n" % name)
        for domain in domains:
            handle.write("address=/%s/#\n" % domain)
    return len(domains)


def action_dns_add_list(request):
    url = (request.get("url") or "").strip()
    if not re.fullmatch(r"https?://\S+", url):
        raise ActionError("url must be http(s)")
    _require_dns()
    name = (request.get("name") or "").strip()
    if not name:
        name = re.sub(r"[^A-Za-z0-9._-]", "-",
                      url.rsplit("/", 1)[-1])[:40] or "list"
    meta = _lists_meta()
    if any(entry.get("name") == name for entry in meta):
        raise ActionError("a list with that name already exists")
    domains = normalize_list_text(_fetch_list(url))
    if not domains:
        raise ActionError("no domain entries found in the list")
    entries = _write_list_file(name, domains)
    meta.append({"name": name, "url": url, "enabled": True,
                 "entries": entries, "updated": int(time.time())})
    _write_lists_meta(meta)
    _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "added": name, "entries": entries,
            "note": "list fetched and activated; dnsmasq restarted."}


def action_dns_update_list(request):
    name = (request.get("name") or "").strip()
    _require_dns()
    meta = _lists_meta()
    entry = next((item for item in meta if item.get("name") == name), None)
    if entry is None:
        raise ActionError("unknown list %r" % name)
    domains = normalize_list_text(_fetch_list(entry["url"]))
    if not domains:
        raise ActionError("no domain entries found in the list")
    entries = _write_list_file(name, domains,
                               enabled=bool(entry.get("enabled", True)))
    entry["entries"] = entries
    entry["updated"] = int(time.time())
    _write_lists_meta(meta)
    if entry.get("enabled", True):
        _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "updated": name, "entries": entries,
            "note": "list refetched; dnsmasq restarted." if entry.get("enabled", True)
            else "list refetched (disabled — no restart needed)."}


def action_dns_remove_list(request):
    name = (request.get("name") or "").strip()
    _require_dns()
    meta = _lists_meta()
    entry = next((item for item in meta if item.get("name") == name), None)
    if entry is None:
        raise ActionError("unknown list %r" % name)
    for enabled in (True, False):
        path = _list_path(name, enabled)
        if os.path.exists(path):
            os.unlink(path)
    _write_lists_meta([item for item in meta if item.get("name") != name])
    _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "removed": name,
            "note": "list removed; dnsmasq restarted."}


def action_dns_set_list_enabled(request):
    name = (request.get("name") or "").strip()
    enabled = bool(request.get("enabled"))
    _require_dns()
    meta = _lists_meta()
    entry = next((item for item in meta if item.get("name") == name), None)
    if entry is None:
        raise ActionError("unknown list %r" % name)
    if bool(entry.get("enabled", True)) != enabled:
        source = _list_path(name, not enabled)
        target = _list_path(name, enabled)
        if os.path.exists(source):
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(source, target)
        entry["enabled"] = enabled
        _write_lists_meta(meta)
        _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "name": name, "enabled": enabled,
            "note": "list %s; dnsmasq restarted."
                    % ("enabled" if enabled else "disabled")}


def action_dns_status(request):
    domains = _blocklist_domains()
    upstream = []
    try:
        with open(DNS_STUBBY, encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r"\s*- address_data:\s*(\S+)", line)
                if match:
                    upstream.append(match.group(1))
    except OSError:
        pass
    return {
        "experimental": True,
        "installed": os.path.isdir(DNS_DIR),
        "dnsmasq": _systemd_unit_state("deco-dnsmasq"),
        "stubby": _systemd_unit_state("deco-stubby"),
        "blocklist_count": len(domains or []),
        "domains": domains or [],
        "lists": _lists_meta(),
        "upstream": _upstream(),
        "upstream_resolved": upstream,
        "recent_blocked": _recent_blocked(),
        "note": ("host-local: the suite runs on the console box, not on a "
                 "Deco node. Redirect the network's DNS at this box to use "
                 "it (guide in the panel)."),
    }


def action_dns_add_domain(request):
    domain = dns_domain(request.get("domain"))
    _require_dns()
    lines = _blocklist_lines() or []
    if domain in _blocklist_domains(lines):
        raise ActionError("%s is already on the blocklist" % domain)
    lines.append("address=/%s/#" % domain)
    with open(DNS_BLOCKLIST, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "added": domain,
            "count": len(_blocklist_domains(lines)),
            "note": "dnsmasq restarted; the block is live."}


def action_dns_remove_domain(request):
    domain = dns_domain(request.get("domain"))
    _require_dns()
    lines = _blocklist_lines() or []
    pattern = re.compile(r"address=/%s/" % re.escape(domain))
    kept = [line for line in lines if not pattern.match(line)]
    if len(kept) == len(lines):
        raise ActionError("%s is not on the blocklist" % domain)
    with open(DNS_BLOCKLIST, "w", encoding="utf-8") as handle:
        handle.write("\n".join(kept) + ("\n" if kept else ""))
    _systemctl_restart("deco-dnsmasq")
    return {"experimental": True, "removed": domain,
            "count": len(_blocklist_domains(kept)),
            "note": "dnsmasq restarted; the block is lifted."}


def action_dns_restart(request):
    service = request.get("service")
    if service not in (None, "", "deco-dnsmasq", "deco-stubby"):
        raise ActionError("service must be deco-dnsmasq or deco-stubby")
    _require_dns()
    units = (service,) if service else ("deco-dnsmasq", "deco-stubby")
    for unit in units:
        _systemctl_restart(unit)
    return {"experimental": True, "restarted": list(units),
            "dnsmasq": _systemd_unit_state("deco-dnsmasq"),
            "stubby": _systemd_unit_state("deco-stubby")}


def _upstream_server(raw, mode):
    if not isinstance(raw, dict):
        raise ActionError("each upstream server must be an object")
    address = str(raw.get("address") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F:.]+", address) \
            and not DNS_HOSTNAME_RE.fullmatch(address):
        raise ActionError("address must be an IP or a hostname")
    server = {"address": address}
    if mode == "dot":
        auth = str(raw.get("tls_auth_name") or "").strip()
        if not DNS_HOSTNAME_RE.fullmatch(auth):
            raise ActionError("tls_auth_name must be the resolver's hostname")
        try:
            port = int(raw.get("tls_port", 853))
        except (TypeError, ValueError):
            raise ActionError("tls_port must be a number")
        if not 1 <= port <= 65535:
            raise ActionError("tls_port must be between 1 and 65535")
        server["tls_auth_name"] = auth
        server["tls_port"] = port
    return server


def action_dns_set_upstream(request):
    """Point the suite's queries at resolvers of the user's choice.

    mode=dot: dnsmasq -> stubby (DoT) -> the servers; mode=plain:
    dnsmasq queries the servers directly and stubby is disabled.
    Up to two servers (primary + backup): stubby round-robins them,
    dnsmasq fails over across its server= lines. The choice lives in
    /etc/deco-dns/upstream.json; stubby.yml and dnsmasq's server=
    lines are regenerated from it.
    """
    mode = (request.get("mode") or "").strip()
    if mode not in ("dot", "plain"):
        raise ActionError("mode must be dot or plain")
    raw_servers = request.get("servers")
    if not isinstance(raw_servers, list) or not 1 <= len(raw_servers) <= 2:
        raise ActionError("servers must be a list of one or two servers")
    servers = [_upstream_server(item, mode) for item in raw_servers]
    _require_dns()
    previous = _upstream()
    cfg = {"mode": mode, "servers": servers}
    _write_upstream(cfg)
    if mode == "dot":
        _regenerate_stubby(cfg)
        _set_dnsmasq_servers([{"address": "127.0.0.1#5300"}])
        if previous.get("mode") != "dot":
            _systemctl_enable_now("deco-stubby")
        else:
            _systemctl_restart("deco-stubby")
        _systemctl_restart("deco-dnsmasq")
        return {"experimental": True, "upstream": cfg,
                "note": "DoT upstream applied; stubby and dnsmasq restarted."}
    _set_dnsmasq_servers(servers)
    _systemctl_restart("deco-dnsmasq")
    if previous.get("mode") == "dot":
        _systemctl_disable("deco-stubby")
    return {"experimental": True, "upstream": cfg,
            "note": "plain upstream applied; dnsmasq queries them directly."}


def _upstream():
    try:
        with open(DNS_UPSTREAM, encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and data.get("mode") in ("dot", "plain"):
            if isinstance(data.get("servers"), list) and data["servers"]:
                return data
            if data.get("address"):  # migrate the single-address form
                server = {"address": str(data["address"])}
                if data.get("tls_auth_name"):
                    server["tls_auth_name"] = str(data["tls_auth_name"])
                if data.get("tls_port"):
                    server["tls_port"] = int(data["tls_port"])
                return {"mode": data["mode"], "servers": [server]}
    except (OSError, ValueError, TypeError):
        pass
    return dict(DNS_UPSTREAM_DEFAULT)


def _write_upstream(cfg):
    with open(DNS_UPSTREAM, "w", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=1)
        handle.write("\n")


def _regenerate_stubby(cfg):
    lines = [
        "# DecoDash DNS suite - encrypted upstream (generated from",
        "# /etc/deco-dns/upstream.json; change it via the console).",
        "resolution_type: GETDNS_RESOLUTION_STUB",
        "dns_transport_list:",
        "  - GETDNS_TRANSPORT_TLS",
        "tls_authentication: GETDNS_AUTHENTICATION_REQUIRED",
        "tls_query_padding_blocksize: 128",
        "edns_client_subnet_private : 1",
        "round_robin_upstreams: 1",
        "idle_timeout: 10000",
        "listen_addresses:",
        "  - 127.0.0.1@5300",
        "upstream_recursive_servers:",
    ]
    for server in cfg["servers"]:
        lines.append("  - address_data: %s" % server["address"])
        lines.append('    tls_auth_name: "%s"' % server["tls_auth_name"])
        lines.append("    tls_port: %d" % int(server.get("tls_port", 853)))
    with open(DNS_STUBBY, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _set_dnsmasq_servers(servers):
    """Rewrite the server= lines in dnsmasq.options (one per server)."""
    try:
        with open(DNS_OPTIONS, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as exc:
        raise ActionError("dnsmasq options unreadable: %s" % exc)
    kept = [line for line in lines if not line.startswith("server=")]
    kept.extend("server=%s\n" % server["address"] for server in servers)
    with open(DNS_OPTIONS, "w", encoding="utf-8") as handle:
        handle.writelines(kept)


def _systemctl_enable_now(unit):
    subprocess.run(("systemctl", "enable", "--now", unit),
                   capture_output=True, text=True, timeout=60)


def _systemctl_disable(unit):
    subprocess.run(("systemctl", "disable", "--now", unit),
                   capture_output=True, text=True, timeout=60)


# --- log feed (syslog push + ring pull) --------------------------------------
#
# The stock firmware streams its log ring remotely (field testing,
# 2026-12-08): UCI system.log_ip + the stock init runs
# `logread -f -r <ip> <port> -u -h hostname(MAC)`. Wire format (measured):
# `<PRI>hostname msg` with no timestamp; UDP datagram = message (TCP glues
# on this build — rejected). The console box runs deco-log-collector, which
# stores per-source rings under /var/lib/deco-log; log_feed reads that
# store. log_ring pulls the on-device ring over the root channel — `logread`
# stdout is the reliable pull path (`-r` backfill is broken by the 1 s
# connect race, so the store only ever holds what arrived since enable).

LOG_DIR = "/var/lib/deco-log"
LOG_MAX_FEED = 500
LOG_MAX_RING = 500
LOG_TS_RE = re.compile(
    r"^(\w{3} \w{3} +\d{1,2} \d{2}:\d{2}:\d{2} \d{4}) (\w+)\.(\w+) (.*)$")
LOG_LEVEL_NAMES = ("emerg", "alert", "crit", "err", "warn",
                   "notice", "info", "debug")
LOG_IP_RE = re.compile(r"[0-9a-fA-F:.]+")
LOG_HOSTNAME_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")
# Resolve the `system` config's type-system section dynamically (the
# vendor names it "system"; don't hard-code that on a stranger's node).
LOG_SECTION_SCRIPT = (
    'SECTION=$(uci show system 2>/dev/null | grep "=system$" | head -1 '
    '| cut -d= -f1)\n'
    '[ -n "$SECTION" ] || SECTION=system.system\n'
)


def log_parse_line(line):
    """One `logread` stdout line -> {ts, facility, level, msg} or {raw}."""
    match = LOG_TS_RE.match(line)
    if not match:
        return {"raw": line}
    ts, facility, level, msg = match.groups()
    try:
        level_number = LOG_LEVEL_NAMES.index(level)
    except ValueError:
        level_number = None
    return {"ts": ts, "facility": facility, "level": level,
            "level_number": level_number, "msg": msg}


def action_log_status(host, request):
    """Read-only: the node's remote-syslog config + ring size."""
    script = (
        'echo "IP|$(uci -q get system.system.log_ip)"\n'
        'echo "PORT|$(uci -q get system.system.log_port)"\n'
        'echo "PROTO|$(uci -q get system.system.log_proto)"\n'
        'echo "RING|$(logread 2>/dev/null | wc -l)"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 30)
    found = {}
    for line in output.splitlines():
        key, sep, value = line.partition("|")
        if sep and key.isupper():
            found[key] = value.strip()
    port = found.get("PORT")
    ring = found.get("RING")
    return {
        "experimental": True,
        "remote": {
            "ip": found.get("IP") or None,
            "port": int(port) if port and port.isdigit() else None,
            "proto": found.get("PROTO") or None,
        },
        "ring_lines": int(ring) if ring and ring.isdigit() else None,
        "note": ("remote syslog not configured — enable it from the Log "
                 "panel to stream this node's log ring to the console box"
                 if not found.get("IP") else
                 "the node streams to %s:%s (%s)" % (
                     found.get("IP"), found.get("PORT") or "514",
                     found.get("PROTO") or "udp")),
    }


def action_log_ring(host, request):
    """Pull the last N lines of the on-device ring (logread stdout)."""
    count = bounded_int(request.get("count", 100), 1, LOG_MAX_RING, "count")
    script = "logread -l %d 2>/dev/null\n" % count
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 45)
    records = [log_parse_line(line) for line in output.splitlines()
               if line.strip()]
    return {"experimental": True, "count": len(records),
            "records": records[-count:],
            "note": "pulled from the RAM ring (~10k lines; a log restart "
                    "clears it)"}


def action_log_set_remote(host, request):
    """Point the node's log ring at the console box (stock ubox push).

    enable: uci set <sec>.log_ip/log_port/log_proto=udp + commit +
    /etc/init.d/log restart (the stock init then runs
    `logread -f -r ... -h hostname(MAC)`). disable: delete the options +
    commit + restart. The restart clears the RAM ring. UDP only: TCP
    glues messages on this build (measured in field testing).
    """
    enable = request.get("enable")
    if not isinstance(enable, bool):
        raise ActionError("enable must be a boolean")
    port = bounded_int(request.get("port", 514), 1, 65535, "port")
    ip = None
    if enable:
        ip = (request.get("ip") or "").strip()
        if not LOG_IP_RE.fullmatch(ip) and not LOG_HOSTNAME_RE.fullmatch(ip):
            raise ActionError("ip must be the console box's address")
        set_lines = (
            'uci set "$SECTION.log_ip=%s"\n'
            'uci set "$SECTION.log_port=%d"\n'
            'uci set "$SECTION.log_proto=udp"\n' % (ip, port)
        )
    else:
        set_lines = (
            'uci -q delete "$SECTION.log_ip"\n'
            'uci -q delete "$SECTION.log_port"\n'
            'uci -q delete "$SECTION.log_proto"\n'
        )
    script = (
        LOG_SECTION_SCRIPT
        + set_lines
        + 'uci commit system\n'
          '/etc/init.d/log restart >/dev/null 2>&1\n'
          'echo "RC|$?"\n'
          'echo "NOW|$(uci -q get "$SECTION.log_ip")"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 60)
    rc_match = re.search(r"^RC\|(-?\d+)$", output, re.MULTILINE)
    now_match = re.search(r"^NOW\|(.*)$", output, re.MULTILINE)
    readback = now_match.group(1).strip() if now_match else None
    if enable and readback != ip:
        raise ActionError("the log service did not take the config "
                          "(readback %r)" % readback)
    if not enable and readback:
        raise ActionError("the log service is still configured "
                          "(readback %r)" % readback)
    return {
        "experimental": True,
        "enable": enable,
        "rc": int(rc_match.group(1)) if rc_match else None,
        "readback": readback,
        "note": ("the node now streams its log ring to %s:%d over UDP; the "
                 "restart cleared the on-device RAM ring" % (ip, port)
                 if enable else
                 "remote syslog removed; the node logs to its RAM ring "
                 "only (the restart cleared it)"),
    }


def action_log_feed(request):
    """Host-local: read the collector store (deco-log-collector)."""
    limit = bounded_int(request.get("limit", 100), 1, LOG_MAX_FEED, "limit")
    source = (request.get("source") or "").strip()
    if not os.path.isdir(LOG_DIR):
        return {"installed": False,
                "note": "the log collector is not installed on this box — "
                        "run install.sh (see the README)"}
    entries = []
    sources = []
    for name in sorted(os.listdir(LOG_DIR)):
        if not name.endswith(".jsonl"):
            continue
        src = name[:-len(".jsonl")]
        lines = 0
        last_ts = None
        host_name = None
        try:
            with open(os.path.join(LOG_DIR, name), encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    lines += 1
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("host"):
                        host_name = record["host"]
                    if isinstance(record.get("ts"), (int, float)):
                        last_ts = record["ts"]
                    entries.append(record)
        except OSError:
            continue
        sources.append({"source": src, "host": host_name,
                        "lines": lines, "last_ts": last_ts})
    if source:
        entries = [entry for entry in entries if entry.get("src") == source]
    entries.sort(key=lambda entry: entry.get("ts") or 0, reverse=True)
    collector = None
    try:
        proc = subprocess.run(("systemctl", "is-active", "deco-log-collector"),
                              capture_output=True, text=True, timeout=10)
        collector = proc.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return {"installed": True, "collector": collector, "sources": sources,
            "entries": entries[:limit],
            "note": "live push feed from the collector store"}


# --- reboot schedule (vendor rsched/tsched path) ------------------------------
#
# The vendor ships the whole path (RE 2026-12-08): UCI
# reboot_schedule.settings (enable/mode/timepoint 'mon-5-0' day-hour-minute)
# -> /etc/init.d/reboot_schedule (procd, S99 enabled) -> the one-shot
# /usr/bin/rsched programs the tsched entry table (tsched_conf -a
# reboot_schedule ...; the init's stop runs -D/-u) -> tsched (running)
# fires the reboot. This action writes the same UCI the app writes and
# reloads the service. Firing a real reboot at a chosen timepoint is the
# honest end-to-end test (not run in acceptance).

REBOOT_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
REBOOT_TIMEPOINT_RE = re.compile(
    r"^(mon|tue|wed|thu|fri|sat|sun)-(\d{1,2})-(\d{1,2})$")
REBOOT_MODE_RE = re.compile(r"^[a-z0-9_]{1,20}$")
REBOOT_SECTION_SCRIPT = (
    'SEC=$(uci show reboot_schedule 2>/dev/null | grep "=reboot$" '
    '| head -1 | cut -d= -f1)\n'
    '[ -n "$SEC" ] || SEC=reboot_schedule.settings\n'
)


def _reboot_timepoint(value):
    match = REBOOT_TIMEPOINT_RE.match((value or "").strip().lower())
    if not match:
        raise ActionError("timepoints must look like mon-5-0 "
                          "(day-hour-minute)")
    day, hour, minute = match.groups()
    if int(hour) > 23 or int(minute) > 59:
        raise ActionError("timepoint hour must be 0-23 and minute 0-59")
    return "%s-%d-%d" % (day, int(hour), int(minute))


def action_reboot_schedule(host, request):
    """Read (command=status) or write (command=apply) the reboot schedule.

    apply: enable on/off, mode (default every_day), 1-7 timepoints. The
    UCI write + service reload reprograms the vendor tsched entry table
    through the stock rsched path; the node reboots at the scheduled
    times when enabled.
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        script = (
            REBOOT_SECTION_SCRIPT
            + 'echo "ENABLE|$(uci -q get "$SEC.enable")"\n'
              'echo "MODE|$(uci -q get "$SEC.mode")"\n'
              'echo "TIMEPOINTS|$(uci -q get "$SEC.timepoint")"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 30)
        found = {}
        for line in output.splitlines():
            key, sep, value = line.partition("|")
            if sep and key.isupper():
                found[key] = value.strip()
        return {
            "experimental": True,
            "enable": (found.get("ENABLE") or "off") == "on",
            "mode": found.get("MODE") or "every_day",
            "timepoints": [item for item in
                           found.get("TIMEPOINTS", "").split() if item],
            "note": "the node reboots at these times when enabled "
                    "(vendor rsched -> tsched path; stock firmware)",
        }
    if command != "apply":
        raise ActionError("command must be status or apply")
    enable = request.get("enable")
    if not isinstance(enable, bool):
        raise ActionError("enable must be a boolean")
    mode = (request.get("mode") or "every_day").strip()
    if not REBOOT_MODE_RE.fullmatch(mode):
        raise ActionError("mode must be a short token like every_day")
    raw_timepoints = request.get("timepoints")
    if (not isinstance(raw_timepoints, list)
            or not 1 <= len(raw_timepoints) <= 7):
        raise ActionError("timepoints must be a list of 1-7 day-H-M values")
    timepoints = [_reboot_timepoint(item) for item in raw_timepoints]
    if len(set(timepoints)) != len(timepoints):
        raise ActionError("duplicate timepoints")
    set_lines = (
        'uci set "$SEC.enable=%s"\n'
        'uci set "$SEC.mode=%s"\n'
        'uci -q delete "$SEC.timepoint"\n'
        % ("on" if enable else "off", mode)
    )
    for timepoint in timepoints:
        set_lines += 'uci add_list "$SEC.timepoint=%s"\n' % timepoint
    script = (
        REBOOT_SECTION_SCRIPT
        + set_lines
        + 'uci commit reboot_schedule\n'
          '/etc/init.d/reboot_schedule reload >/dev/null 2>&1\n'
          'echo "RC|$?"\n'
          'echo "ENABLE|$(uci -q get "$SEC.enable")"\n'
          'echo "TIMEPOINTS|$(uci -q get "$SEC.timepoint")"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 60)
    rc_match = re.search(r"^RC\|(-?\d+)$", output, re.MULTILINE)
    enable_match = re.search(r"^ENABLE\|(.*)$", output, re.MULTILINE)
    timepoint_match = re.search(r"^TIMEPOINTS\|(.*)$", output,
                                re.MULTILINE)
    readback_enable = (enable_match.group(1).strip() == "on"
                       if enable_match else None)
    readback_timepoints = (timepoint_match.group(1).split()
                           if timepoint_match else [])
    if readback_enable != enable:
        raise ActionError("the reboot schedule did not take "
                          "(readback enable %r)" % readback_enable)
    if sorted(readback_timepoints) != sorted(timepoints):
        raise ActionError("the reboot schedule did not take "
                          "(readback timepoints %r)" % readback_timepoints)
    return {
        "experimental": True,
        "enable": enable,
        "mode": mode,
        "timepoints": timepoints,
        "rc": int(rc_match.group(1)) if rc_match else None,
        "note": ("the node reboots at these times (vendor rsched -> tsched "
                 "path, reloaded); set a timepoint a few minutes out to "
                 "test with a real reboot"
                 if enable else
                 "the schedule is disabled; no reboots will fire"),
    }


# --- wifi schedule (vendor bedtime-off path) ----------------------------------
#
# RE 2026-12-08: the daemon /usr/bin/wifi-schedule reads UCI
# wifi_schedule_sync.settings (enable, begin_time/end_time in
# minutes-from-midnight, schedule_2g/5g/6g/5g2 band flags, stop_schedule,
# user_set, total_time) + eco_mode.eco_mode.enable. Inside the window it
# turns the flagged bands OFF — the daemon's own string settles it:
# "Begin time is equal to end time! Why not turn off Wi-Fi???" — via
# /usr/bin/wifi_schedule.sh, which toggles VAP states in the `wifi` UCI
# config + /var/state/wifi and restarts repacd (the radios really go
# down: a brief client drop when the window fires). The init packs the
# cfg colon-delimited into /tmp/wifi_schedule_tmp; records
# (wifi_schedule.records) are daemon-written runtime state.

WIFI_SCHED_SECTION_SCRIPT = (
    'SEC=$(uci show wifi_schedule_sync 2>/dev/null | grep "=settings$" '
    '| head -1 | cut -d= -f1)\n'
    '[ -n "$SEC" ] || SEC=wifi_schedule_sync.settings\n'
)


def _wifi_sched_minutes(value, label):
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ActionError("%s must be minutes from midnight (0-1439)"
                          % label)
    if not 0 <= minutes <= 1439:
        raise ActionError("%s must be between 0 and 1439" % label)
    return minutes


def action_wifi_schedule(host, request):
    """Read (command=status) or write (command=apply) the Wi-Fi schedule.

    apply: enable bool, begin_time/end_time minutes-from-midnight (the
    OFF window; wrapping allowed — the daemon handles begin > end), bands
    2g/5g/6g bools (5g2/user_set/total_time pass through untouched).
    Writes UCI wifi_schedule_sync + commits + restarts the service (clean
    re-init: the init rewrites /tmp/wifi_schedule_tmp, the daemon re-reads).
    WARNING: enable=on with a window covering now takes the radios down
    for real (VAP toggle + repacd restart).
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        script = (
            WIFI_SCHED_SECTION_SCRIPT
            + 'echo "ENABLE|$(uci -q get "$SEC.enable")"\n'
              'echo "BEGIN|$(uci -q get "$SEC.begin_time")"\n'
              'echo "END|$(uci -q get "$SEC.end_time")"\n'
              'echo "BANDS|$(uci -q get "$SEC.schedule_2g") '
              '$(uci -q get "$SEC.schedule_5g") '
              '$(uci -q get "$SEC.schedule_6g") '
              '$(uci -q get "$SEC.schedule_5g2")"\n'
              'echo "ECO|$(uci -q get eco_mode.eco_mode.enable)"\n'
              'echo "DAEMON|$(ps w | grep "[w]ifi-schedule" | head -1)"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 30)
        found = {}
        for line in output.splitlines():
            key, sep, value = line.partition("|")
            if sep and key.isupper():
                found[key] = value.strip()
        bands_raw = found.get("BANDS", "").split()
        bands = {}
        for index, key in enumerate(("2g", "5g", "6g", "5g2")):
            bands[key] = bands_raw[index] == "1" if index < len(bands_raw) \
                else None

        def as_minutes(value):
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        return {
            "experimental": True,
            "enable": found.get("ENABLE") == "1",
            "begin_time": as_minutes(found.get("BEGIN")),
            "end_time": as_minutes(found.get("END")),
            "bands": bands,
            "eco_enable": found.get("ECO") == "1",
            "daemon": bool(found.get("DAEMON")),
            "note": "inside the window the flagged bands turn OFF; outside "
                    "it they come back ON (vendor wifi-schedule daemon)",
        }
    if command != "apply":
        raise ActionError("command must be status or apply")
    enable = request.get("enable")
    if not isinstance(enable, bool):
        raise ActionError("enable must be a boolean")
    begin = _wifi_sched_minutes(request.get("begin_time"), "begin_time")
    end = _wifi_sched_minutes(request.get("end_time"), "end_time")
    bands = request.get("bands")
    if not isinstance(bands, dict):
        raise ActionError("bands must be an object with 2g/5g/6g booleans")
    band_values = {}
    for key in ("2g", "5g", "6g"):
        value = bands.get(key)
        if not isinstance(value, bool):
            raise ActionError("bands.%s must be a boolean" % key)
        band_values[key] = "1" if value else "0"
    set_lines = (
        'uci set "$SEC.enable=%d"\n'
        'uci set "$SEC.begin_time=%d"\n'
        'uci set "$SEC.end_time=%d"\n'
        'uci set "$SEC.schedule_2g=%s"\n'
        'uci set "$SEC.schedule_5g=%s"\n'
        'uci set "$SEC.schedule_6g=%s"\n'
        % (1 if enable else 0, begin, end,
           band_values["2g"], band_values["5g"], band_values["6g"])
    )
    script = (
        WIFI_SCHED_SECTION_SCRIPT
        + set_lines
        + 'uci commit wifi_schedule_sync\n'
          '/etc/init.d/wifi-schedule restart >/dev/null 2>&1\n'
          'echo "RC|$?"\n'
          'echo "ENABLE|$(uci -q get "$SEC.enable")"\n'
          'echo "BEGIN|$(uci -q get "$SEC.begin_time")"\n'
          'echo "END|$(uci -q get "$SEC.end_time")"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 60)
    rc_match = re.search(r"^RC\|(-?\d+)$", output, re.MULTILINE)
    enable_match = re.search(r"^ENABLE\|(.*)$", output, re.MULTILINE)
    begin_match = re.search(r"^BEGIN\|(.*)$", output, re.MULTILINE)
    end_match = re.search(r"^END\|(.*)$", output, re.MULTILINE)
    readback = {
        "enable": (enable_match.group(1).strip() if enable_match else None),
        "begin": (begin_match.group(1).strip() if begin_match else None),
        "end": (end_match.group(1).strip() if end_match else None),
    }
    expected = {"enable": "1" if enable else "0",
                "begin": str(begin), "end": str(end)}
    if readback != expected:
        raise ActionError("the wifi schedule did not take (readback %r)"
                          % readback)
    return {
        "experimental": True,
        "enable": enable,
        "begin_time": begin,
        "end_time": end,
        "bands": {key: band_values[key] == "1" for key in band_values},
        "rc": int(rc_match.group(1)) if rc_match else None,
        "note": ("the schedule is live: inside %02d:%02d-%02d:%02d the "
                 "flagged bands turn OFF and come back ON outside it — the "
                 "VAP toggle + repacd restart drops those clients briefly "
                 "when it fires" % (begin // 60, begin % 60,
                                    end // 60, end % 60)
                 if enable else
                 "the schedule is disabled; the bands stay as they are"),
    }


# --- traffic stats (read-only readout) ----------------------------------------
#
# RE 2026-12-08: the tfstats daemon (ubus object `tfstats`) tracks
# per-client flows: `get` returns {total, tfslist:[{mac, ip, total_byte,
# tx_byte, rx_byte, ...}]} (live entries, BYTES), `get_wan`/`get_sta`
# return counters. The month_traffic UCI keeps per-month sections
# (named YYYY+M, e.g. 202612): total_flow, flow_count_list (daily,
# JSON-array-in-UCI), client_flow_list ([{flow, mac}, ...], vendor flow
# units — likely KB), time (epoch). Observed on an AP-mode satellite:
# the mesh's bridged flows are counted there too, so the readout works
# without gateway role. MACs arrive dashed-lowercase; normalised to
# colon form for display matching. Read-only: no set_entry/pause.

TRAFFIC_MAC_RE = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


def _traffic_mac(value):
    mac = (value or "").strip().lower().replace("-", ":")
    return mac if TRAFFIC_MAC_RE.fullmatch(mac) else (value or None)


def action_traffic_stats(host, request):
    """Read-only: the node's live traffic entries + monthly counters."""
    script = (
        'echo "GET|$(ubus call tfstats get 2>/dev/null | tr -d \'\\n\')"\n'
        'echo "WAN|$(ubus call tfstats get_wan 2>/dev/null | tr -d \'\\n\')"\n'
        'echo "STA|$(ubus call tfstats get_sta 2>/dev/null | tr -d \'\\n\')"\n'
        'SEC=$(uci show month_traffic 2>/dev/null | grep "=monthly_traffic" '
        '| tail -1 | cut -d= -f1)\n'
        'echo "MONTH_SEC|$SEC"\n'
        'echo "MONTH_TOTAL|$(uci -q get "$SEC.total_flow" 2>/dev/null)"\n'
        'echo "MONTH_DAILY|$(uci -q get "$SEC.flow_count_list" 2>/dev/null)"\n'
        'echo "MONTH_TIME|$(uci -q get "$SEC.time" 2>/dev/null)"\n'
        'echo "MONTH_CLIENTS|$(uci -q get "$SEC.client_flow_list" '
        '2>/dev/null)"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 45)
    found = {}
    for line in output.splitlines():
        key, sep, value = line.partition("|")
        if sep and key.isupper():
            found[key] = value.strip()

    def as_json(key):
        try:
            return json.loads(found.get(key) or "")
        except ValueError:
            return None

    live_raw = as_json("GET") or {}
    tfslist = [entry for entry in live_raw.get("tfslist", [])
               if isinstance(entry, dict)]
    month_clients = []
    try:
        for entry in json.loads(found.get("MONTH_CLIENTS") or "[]"):
            if isinstance(entry, dict) and entry.get("mac"):
                month_clients.append({"mac": _traffic_mac(entry["mac"]),
                                      "flow": entry.get("flow", 0)})
    except ValueError:
        pass
    month_daily = []
    try:
        parsed_daily = json.loads(found.get("MONTH_DAILY") or "[]")
        if isinstance(parsed_daily, list):
            month_daily = parsed_daily
    except ValueError:
        pass
    try:
        month_total = int(found.get("MONTH_TOTAL", ""))
    except ValueError:
        month_total = None
    try:
        updated = int(found.get("MONTH_TIME", ""))
    except ValueError:
        updated = None
    return {
        "experimental": True,
        "wan": as_json("WAN") or {},
        "sta": as_json("STA") or {},
        "live": [{"mac": _traffic_mac(entry.get("mac")),
                  "ip": entry.get("ip"),
                  "total_byte": entry.get("total_byte"),
                  "tx_byte": entry.get("tx_byte"),
                  "rx_byte": entry.get("rx_byte")}
                 for entry in tfslist],
        "month": {
            "section": found.get("MONTH_SEC") or None,
            "total_flow": month_total,
            "daily": month_daily,
            "updated": updated,
            "clients": month_clients,
        },
        "note": "read-only: live entries in bytes; monthly flows in vendor "
                "units (likely KB)",
    }


# --- UPnP / IGD (vendor miniupnpd path) ---------------------------------------
#
# RE 2026-12-08: /etc/init.d/miniupnpd (OpenWrt rc.common, START=95, procd)
# gates on sysmode: start_service exits 0 unless sysmode.sysmode.mode is
# 'Router' — UPnP/IGD is a gateway-role feature; in AP mode the config is
# kept but the daemon never runs. boot()/load_config() copies
# upnpd_sync.config.enable_upnp + enable_natpmp into upnpd.config (the
# effective config) and commits — so a control action must write BOTH
# (upnpd + upnpd_sync) or the next start reverts it. Lease file:
# /var/upnp.leases (upnpd.config.upnp_lease_file), only present once the
# daemon has run. Runtime port mappings live in the lease file; the
# init's conf_rule_add rule schema (action/ext_ports/int_addr/int_ports +
# max_rules from /etc/profile.d) is not exposed here (v1: on/off + state).

UPNP_PREAMBLE = (
    'SEC=$(uci show upnpd 2>/dev/null | head -1 | cut -d= -f1)\n'
    '[ -n "$SEC" ] || SEC=upnpd.config\n'
    'SYNC=$(uci show upnpd_sync 2>/dev/null | head -1 | cut -d= -f1)\n'
    '[ -n "$SYNC" ] || SYNC=upnpd_sync.config\n'
)
UPNP_LEASE_FILE = "/var/upnp.leases"


def _marker_fields(output):
    """KEY|value marker lines from a device script (values may contain
    pipes only after the first separator)."""
    found = {}
    for line in output.splitlines():
        key, sep, value = line.partition("|")
        if sep and key.isupper():
            found[key] = value.strip()
    return found


def _upnp_markers(output):
    return _marker_fields(output)


def action_upnp(host, request):
    """UPnP/IGD state and on/off control for one node.

    The vendor daemon only runs in Router (gateway) mode — the init's
    start_service exits otherwise. enable/disable write BOTH configs
    (upnpd + upnpd_sync; the init re-copies sync -> upnpd at every
    start, so a one-sided write reverts at boot) and drive the service.
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        script = (
            UPNP_PREAMBLE
            + 'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
              'echo "ENABLED|$(uci -q get "$SEC.enable_upnp")"\n'
              'echo "NATPMP|$(uci -q get "$SEC.enable_natpmp")"\n'
              'echo "SYNC_ENABLED|$(uci -q get "$SYNC.enable_upnp")"\n'
              'echo "RUNNING|$(ps w | grep "[m]iniupnpd" | head -1)"\n'
              'echo "LEASES|$([ -f %s ] && wc -l < %s || echo NA)"\n'
            % (UPNP_LEASE_FILE, UPNP_LEASE_FILE)
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 30)
        found = _upnp_markers(output)
        try:
            leases = int(found.get("LEASES", ""))
        except ValueError:
            leases = None
        sysmode = found.get("SYSMODE") or "?"
        running = bool(found.get("RUNNING"))
        note = ("the daemon only runs in Router (gateway) mode — this node "
                "is '%s', so UPnP stays off here by design" % sysmode
                if not running and sysmode != "Router" else
                "IGD mappings clients create at runtime land in "
                + UPNP_LEASE_FILE + " once the daemon has run")
        return {
            "experimental": True,
            "sysmode": sysmode,
            "enabled": found.get("ENABLED") == "1",
            "natpmp": found.get("NATPMP") == "1",
            "sync_enabled": found.get("SYNC_ENABLED") == "1",
            "running": running,
            "leases": leases,
            "note": note,
        }
    if command not in ("enable", "disable"):
        raise ActionError("command must be status, enable or disable")
    enable = command == "enable"
    value = "1" if enable else "0"
    service = ('/etc/init.d/miniupnpd enable >/dev/null 2>&1\n'
               '/etc/init.d/miniupnpd start >/dev/null 2>&1\n'
               if enable else
               '/etc/init.d/miniupnpd stop >/dev/null 2>&1\n')
    script = (
        UPNP_PREAMBLE
        + 'uci set "$SEC.enable_upnp=%s"\n'
          'uci set "$SYNC.enable_upnp=%s"\n'
          'uci commit upnpd\n'
          'uci commit upnpd_sync\n' % (value, value)
        + service
        + 'echo "RC|$?"\n'
          'sleep 2\n'
          'echo "ENABLED|$(uci -q get "$SEC.enable_upnp")"\n'
          'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
          'echo "RUNNING|$(ps w | grep "[m]iniupnpd" | head -1)"\n'
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 60)
    found = _upnp_markers(output)
    if found.get("ENABLED") != value:
        raise ActionError("the upnp config did not take (readback %r)"
                          % found.get("ENABLED"))
    sysmode = found.get("SYSMODE") or "?"
    running = bool(found.get("RUNNING"))
    if not enable:
        note = ("UPnP disabled in both configs (upnpd + upnpd_sync); the "
                "service is stopped")
    elif running:
        note = ("UPnP enabled — miniupnpd is running; IGD mappings clients "
                "create land in " + UPNP_LEASE_FILE)
    elif sysmode != "Router":
        note = ("UPnP config saved in both files, but this node is '%s' "
                "mode: the vendor init only starts the daemon in Router "
                "(gateway) mode — it stays off here by design" % sysmode)
    else:
        note = ("UPnP config saved; the daemon did not come up — check "
                "/tmp/upnpLog and logread on the node")
    return {
        "experimental": True,
        "enable": enable,
        "rc": int(found["RC"]) if found.get("RC", "").lstrip("-").isdigit()
              else None,
        "sysmode": sysmode,
        "running": running,
        "note": note,
    }


# --- ddns (vendor wrapper over OpenWrt ddns-scripts) --------------------------
#
# RE 2026-12-08: /usr/sbin/ddns (TP-Link wrapper, 2014) drives
# /usr/lib/ddns/dynamic_dns_updater.sh (OpenWrt's classic updater,
# TP-Link-extended with DDNS_EXT_VER=1) for the noip/dyndns service
# sections; the provider selector (ddns.provider.provider) also offers
# 'tp-link' (the app's own DDNS — deliberately not offered here).
# Runtime state: /var/run/dynamic_dns/<service>.pid + .logined,
# `ddns state <svc>` (uci state; 1 = not launched), `ddns logined
# <svc>` (0 until the first successful update). The wrapper's start
# resolves the wan interface and runs
# start_daemon_for_all_ddns_sections; stop kills pgrep "dynami[c]" +
# clears the state. The vendor sections ship WITHOUT domain/credentials
# (the app creates them); schema = OpenWrt ddns-scripts (domain,
# username, password, ip_source, intervals, enabled). The password
# travels inside the device script (staged on tmpfs, swept) — the
# character set is restricted so no shell metacharacter can reach the
# device (radio_knobs discipline), and status reports its LENGTH only.

DDNS_SAFE_RE = re.compile(r"[A-Za-z0-9._@%+=\-]{1,64}")
DDNS_DOMAIN_RE = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
DDNS_PROVIDERS = ("noip", "dyndns")


def action_ddns(host, request):
    """DDNS state and configuration for one node (noip/dyndns sections).

    set: provider (noip|dyndns), domain, username, password — writes
    the service section + the provider selector, commits, and restarts
    the vendor wrapper so the updater daemon picks the change up. The
    tp-link provider (the app's own DDNS) is not offered here.
    Credentials land in UCI plaintext (standard for router DDNS).
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        script = (
            'echo "PROVIDER|$(uci -q get ddns.provider.provider)"\n'
            'echo "NOIP_ENABLED|$(uci -q get ddns.noip.enabled)"\n'
            'echo "NOIP_DOMAIN|$(uci -q get ddns.noip.domain)"\n'
            'echo "NOIP_USER|$(uci -q get ddns.noip.username)"\n'
            'echo "NOIP_PASSLEN|$(uci -q get ddns.noip.password '
            '2>/dev/null | wc -c)"\n'
            'echo "NOIP_STATE|$(/usr/sbin/ddns state noip 2>/dev/null)"\n'
            'echo "NOIP_LOGINED|$(/usr/sbin/ddns logined noip 2>/dev/null)"\n'
            'echo "DYNDNS_ENABLED|$(uci -q get ddns.dyndns.enabled)"\n'
            'echo "DYNDNS_DOMAIN|$(uci -q get ddns.dyndns.domain)"\n'
            'echo "DYNDNS_USER|$(uci -q get ddns.dyndns.username)"\n'
            'echo "DYNDNS_PASSLEN|$(uci -q get ddns.dyndns.password '
            '2>/dev/null | wc -c)"\n'
            'echo "DYNDNS_STATE|$(/usr/sbin/ddns state dyndns '
            '2>/dev/null)"\n'
            'echo "DYNDNS_LOGINED|$(/usr/sbin/ddns logined dyndns '
            '2>/dev/null)"\n'
            'echo "RUNNING|$(ps w | grep "[d]ynamic_dns" | head -1)"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 30)
        found = _marker_fields(output)
        services = {}
        for svc in DDNS_PROVIDERS:
            prefix = svc.upper()
            services[svc] = {
                "enabled": found.get(prefix + "_ENABLED") == "on",
                "domain": found.get(prefix + "_DOMAIN") or None,
                "username": found.get(prefix + "_USER") or None,
                "has_password": int(
                    found.get(prefix + "_PASSLEN") or 0) > 0,
                "state": found.get(prefix + "_STATE") or None,
                "logined": found.get(prefix + "_LOGINED") or None,
            }
        return {
            "experimental": True,
            "provider": found.get("PROVIDER") or "?",
            "services": services,
            "running": bool(found.get("RUNNING")),
            "note": "the tp-link provider is the app's own DDNS and is "
                    "not managed here; state 1 = not launched, logined "
                    "flips to 1 after the first successful update",
        }
    if command != "set":
        raise ActionError("command must be status or set")
    provider = (request.get("provider") or "").strip()
    if provider not in DDNS_PROVIDERS:
        raise ActionError("provider must be noip or dyndns")
    domain = (request.get("domain") or "").strip()
    if not DDNS_DOMAIN_RE.fullmatch(domain):
        raise ActionError("domain must be a hostname like example.com")
    username = (request.get("username") or "").strip()
    if not DDNS_SAFE_RE.fullmatch(username):
        raise ActionError("username must be 1-64 characters from "
                          "A-Z a-z 0-9 . _ @ % + = -")
    password = request.get("password") or ""
    if not DDNS_SAFE_RE.fullmatch(password):
        raise ActionError("password must be 1-64 characters from "
                          "A-Z a-z 0-9 . _ @ % + = -")
    script = (
        'uci set ddns.provider.provider=%s\n'
        'uci set ddns.%s.domain=%s\n'
        'uci set ddns.%s.username=%s\n'
        'uci set ddns.%s.password=%s\n'
        'uci set ddns.%s.enabled=on\n'
        'uci commit ddns\n'
        '/usr/sbin/ddns start %s >/dev/null 2>&1\n'
        'echo "RC|$?"\n'
        'sleep 2\n'
        'echo "DOMAIN|$(uci -q get ddns.%s.domain)"\n'
        'echo "STATE|$(/usr/sbin/ddns state %s 2>/dev/null)"\n'
        'echo "RUNNING|$(ps w | grep "[d]ynamic_dns" | head -1)"\n'
        % (provider, provider, domain, provider, username,
           provider, password, provider, provider, provider, provider)
    )
    with open_transport(host) as transport:
        output = run_with_retry(transport, script, 60)
    found = _marker_fields(output)
    if found.get("DOMAIN") != domain:
        raise ActionError("the ddns config did not take (readback %r)"
                          % found.get("DOMAIN"))
    return {
        "experimental": True,
        "provider": provider,
        "domain": domain,
        "rc": int(found["RC"]) if found.get("RC", "").lstrip("-").isdigit()
              else None,
        "state": found.get("STATE") or None,
        "running": bool(found.get("RUNNING")),
        "note": ("DDNS configured for %s (%s, user %s) — the updater was "
                 "started (the vendor init's own invocation); logined flips "
                 "to 1 after the first successful update. In AP mode there "
                 "is no WAN to publish, so the daemon may stay idle — it "
                 "runs on a gateway. Credentials live in the node's UCI "
                 "(plaintext, standard for router DDNS).)"
                 % (provider, domain, username)),
    }


# --- port forwarding (stock OpenWrt firewall redirects) ------------------------
#
# RE 2026-12-09, corrected after reading the engine source ON THE
# DEVICE: this firmware does NOT run firewall3 (no fw3 binary) — it
# runs the AA-era OpenWrt shell firewall (/etc/init.d/firewall ->
# /lib/firewall/core.sh; the vendor kept tpcmd.sh on top). The schema
# is therefore core_redirect.sh's, not fw3's: a `redirect` section
# takes name, src (zone), src_ip, src_dip, src_mac, src_port (a
# --sport match — rare), src_dport (the EXTERNAL port clients connect
# to — the --dport match), dest, dest_ip (the INTERNAL ip), dest_port
# (the internal port), proto (default "tcpudp"), family, target (DNAT
# or SNAT only) and extra — there is NO `enabled` option, and DNAT
# requires src plus dest_ip or dest_port (the engine logs and skips
# anything else). Port ranges are dash-separated in UCI ("8000-8010";
# fw_get_port_range splits on "-"); a leading "!" negates (not exposed
# here). The engine also installs the FORWARD-ACCEPT for DNAT traffic
# itself, into zone_<src>[_forward]. Earlier target_ip/target_port
# writes were unknown options — the engine skipped the rule, which is
# why the first acceptance run never materialised a DNAT (the
# "no WAN" theory was wrong).

PORT_FWD_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
PORT_FWD_PORT_RE = re.compile(r"\d{1,5}(-\d{1,5})?")
PORT_FWD_IP_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
PORT_FWD_LIST_SCRIPT = (
    'for SEC in $(uci show firewall 2>/dev/null | grep "=redirect$" '
    '| cut -d= -f1); do\n'
    '  echo "RULE|$SEC|$(uci -q get $SEC.name)|$(uci -q get $SEC.src)'
    '|$(uci -q get $SEC.src_dip)|$(uci -q get $SEC.src_port)'
    '|$(uci -q get $SEC.src_dport)|$(uci -q get $SEC.proto)'
    '|$(uci -q get $SEC.dest_ip)|$(uci -q get $SEC.dest_port)'
    '|$(uci -q get $SEC.target)"\n'
    'done\n'
)


def _port_fwd_port(value, label):
    value = (value or "").strip()
    if not PORT_FWD_PORT_RE.fullmatch(value):
        raise ActionError("%s must be a port or a range like 8000-8010"
                          % label)
    parts = [int(part) for part in value.split("-")]
    if any(part > 65535 for part in parts):
        raise ActionError("%s must be within 1-65535" % label)
    if len(parts) == 2 and parts[0] > parts[1]:
        raise ActionError("%s range must ascend" % label)
    return value


def _port_fwd_ip(value, label):
    value = (value or "").strip()
    if not PORT_FWD_IP_RE.fullmatch(value):
        raise ActionError("%s must be an IPv4 address" % label)
    if any(int(part) > 255 for part in value.split(".")):
        raise ActionError("%s has an octet over 255" % label)
    return value


def action_port_forward(host, request):
    """List, add or remove firewall redirect sections on one node.

    Stock OpenWrt firewall3 path: uci add/delete of `redirect` sections
    + commit + `/etc/init.d/firewall restart`. The reload rebuilds the
    rule set — a brief WAN blip on a gateway node. v1: proto tcp or udp
    (both = two rules), src zone 'wan'.
    """
    command = (request.get("command") or "list").strip()
    if command == "list":
        with open_transport(host) as transport:
            output = run_with_retry(transport, PORT_FWD_LIST_SCRIPT, 30)
        rules = []
        for line in output.splitlines():
            if not line.startswith("RULE|"):
                continue
            fields = line.split("|")[1:]
            if len(fields) < 10:
                continue
            (section, name, src, src_dip, src_port, src_dport, proto,
             dest_ip, dest_port, target) = fields[:10]
            rules.append({"section": section, "name": name or None,
                          "src": src or None, "src_dip": src_dip or None,
                          "src_port": src_port or None,
                          "src_dport": src_dport or None,
                          "proto": proto or None,
                          "dest_ip": dest_ip or None,
                          "dest_port": dest_port or None,
                          "target": target or None})
        return {"experimental": True, "rules": rules,
                "note": "stock OpenWrt firewall redirects (the node's "
                        "/lib/firewall shell engine); they carry traffic "
                        "where the node has a WAN (gateway mode)"}
    if command == "add":
        name = (request.get("name") or "").strip()
        if not PORT_FWD_NAME_RE.fullmatch(name):
            raise ActionError("name must be 1-32 characters from "
                              "A-Z a-z 0-9 _ -")
        proto = (request.get("proto") or "").strip()
        if proto not in ("tcp", "udp", "both"):
            raise ActionError("proto must be tcp, udp or both")
        src_port = _port_fwd_port(request.get("src_port"), "src_port")
        target_ip = _port_fwd_ip(request.get("target_ip"), "target_ip")
        target_port = (_port_fwd_port(request.get("target_port"),
                                      "target_port")
                       if (request.get("target_port") or "").strip()
                       else None)
        # core_redirect.sh schema: src_dport = the external port clients
        # connect to (--dport match); dest_ip/dest_port = the internal
        # side (DNAT rewrite); proto tcpudp covers both; target DNAT is
        # written explicitly. No `enabled` option exists in this engine.
        sets = ['uci set $SEC.name=%s' % name,
                'uci set $SEC.src=wan',
                'uci set $SEC.src_dport=%s' % src_port,
                'uci set $SEC.proto=%s' % ("tcpudp" if proto == "both"
                                           else proto),
                'uci set $SEC.dest_ip=%s' % target_ip,
                'uci set $SEC.target=DNAT']
        if target_port:
            sets.append('uci set $SEC.dest_port=%s' % target_port)
        script = (
            'uci add firewall redirect\n'
            'SEC=firewall.@redirect[-1]\n'
            + "\n".join(sets) + "\n"
            + 'uci commit firewall\n'
              '/etc/init.d/firewall restart >/dev/null 2>&1\n'
              'echo "RC|$?"\n'
              'echo "NAME|$(uci -q get $SEC.name)"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 60)
        found = _marker_fields(output)
        if found.get("NAME") != name:
            raise ActionError("the redirect did not take (readback %r)"
                              % found.get("NAME"))
        return {"experimental": True, "added": name,
                "proto": "tcpudp" if proto == "both" else proto,
                "src_port": src_port, "target_ip": target_ip,
                "target_port": target_port,
                "rc": int(found["RC"])
                if found.get("RC", "").lstrip("-").isdigit() else None,
                "note": "redirect added (DNAT wan:%s -> %s:%s) and the "
                        "firewall rules reloaded (a brief blip on a "
                        "gateway node)"
                        % (src_port, target_ip, target_port or src_port)}
    if command == "remove":
        name = (request.get("name") or "").strip()
        if not PORT_FWD_NAME_RE.fullmatch(name):
            raise ActionError("name must be 1-32 characters from "
                              "A-Z a-z 0-9 _ -")
        script = (
            'FOUND=""\n'
            'for SEC in $(uci show firewall 2>/dev/null | grep '
            '"=redirect$" | cut -d= -f1); do\n'
            '  [ "$(uci -q get $SEC.name)" = "%s" ] && FOUND=$SEC && break\n'
            'done\n'
            'if [ -z "$FOUND" ]; then echo "RC|404"; exit 0; fi\n'
            'uci delete $FOUND\n'
            'uci commit firewall\n'
            '/etc/init.d/firewall restart >/dev/null 2>&1\n'
            'echo "RC|$?"\n'
            'echo "REMOVED|$FOUND"\n' % name
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 60)
        found = _marker_fields(output)
        if found.get("RC") == "404":
            raise ActionError("no rule named %r on this node" % name)
        return {"experimental": True, "removed": name,
                "section": found.get("REMOVED") or None,
                "rc": int(found["RC"])
                if found.get("RC", "").lstrip("-").isdigit() else None,
                "note": "redirect removed and the firewall rules reloaded"}
    raise ActionError("command must be list, add or remove")


# --- firewall (stock OpenWrt firewall zones + rules) ---------------------------
#
# RE 2026-12-09, corrected after reading the engine source ON THE
# DEVICE: the firewall is the AA-era OpenWrt shell engine
# (/etc/init.d/firewall -> /lib/firewall/core.sh; NOT firewall3 — no
# fw3 binary). core_rule.sh's `rule` schema: name, src (zone), src_ip,
# src_mac, src_port (a --sport match), dest, dest_ip, dest_port (the
# --dport match — the service port that matters for block rules),
# icmp_type, proto (default "tcpudp"; the engine loops over space-
# separated tokens, so "tcp udp" also parses), target (default REJECT;
# NOTRACK special), family, limit, limit_burst, extra — there is NO
# `enabled` option. Port ranges are dash-separated ("8000-8010"); a
# leading "!" negates (not exposed). A src-only rule lands in the
# zone_<src> INPUT chain; zone policies stay read-only here by design
# (a WAN input mistake locks a stranger out). The vendor's own NAT
# layer (/lib/nat: nat_global/nat_alg/nat_dmz + /sbin/fc) is separate
# — the DMZ chain seen in nat PREROUTING comes from there.

FW_TARGETS = ("ACCEPT", "DROP", "REJECT")
FW_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
FW_ZONE_RE = re.compile(r"[a-z0-9_]{1,20}")
FW_IP_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?")
FW_STATUS_SCRIPT = (
    'for SEC in $(uci show firewall 2>/dev/null | grep "=zone$" '
    '| cut -d= -f1); do\n'
    '  echo "ZONE|$SEC|$(uci -q get $SEC.name)|$(uci -q get $SEC.network)'
    '|$(uci -q get $SEC.input)|$(uci -q get $SEC.forward)'
    '|$(uci -q get $SEC.output)"\n'
    'done\n'
    'for SEC in $(uci show firewall 2>/dev/null | grep "=rule$" '
    '| cut -d= -f1); do\n'
    '  echo "RULE|$SEC|$(uci -q get $SEC.name)|$(uci -q get $SEC.src)'
    '|$(uci -q get $SEC.src_ip)|$(uci -q get $SEC.proto)'
    '|$(uci -q get $SEC.src_port)|$(uci -q get $SEC.dest_ip)'
    '|$(uci -q get $SEC.dest_port)|$(uci -q get $SEC.target)"\n'
    'done\n'
)


def _fw_proto(value):
    token = (value or "").strip().lower()
    if token == "both":
        return "tcpudp"
    if token not in ("tcp", "udp"):
        raise ActionError("proto must be tcp, udp or both")
    return token


def _fw_ip(value, label):
    value = (value or "").strip()
    if not value:
        return None
    if not FW_IP_RE.fullmatch(value):
        raise ActionError("%s must be an IPv4 address or CIDR" % label)
    ip_part = value.split("/")[0]
    if any(int(part) > 255 for part in ip_part.split(".")):
        raise ActionError("%s has an octet over 255" % label)
    if "/" in value and int(value.split("/")[1]) > 32:
        raise ActionError("%s prefix must be /0-/32" % label)
    return value


def _fw_name(value):
    value = (value or "").strip()
    if not FW_NAME_RE.fullmatch(value):
        raise ActionError("name must be 1-32 characters from "
                          "A-Z a-z 0-9 _ -")
    return value


def _fw_zones_from(output):
    zones = []
    for line in output.splitlines():
        if not line.startswith("ZONE|"):
            continue
        fields = line.split("|")[1:]
        if len(fields) < 6:
            continue
        section, name, network, inp, fwd, out = fields[:6]
        zones.append({"section": section, "name": name or None,
                      "network": network or None, "input": inp or None,
                      "forward": fwd or None, "output": out or None})
    return zones


def _fw_rules_from(output):
    rules = []
    for line in output.splitlines():
        if not line.startswith("RULE|"):
            continue
        fields = line.split("|")[1:]
        if len(fields) < 9:
            continue
        (section, name, src, src_ip, proto, src_port, dest_ip, dest_port,
         target) = fields[:9]
        rules.append({"section": section, "name": name or None,
                      "src": src or None, "src_ip": src_ip or None,
                      "proto": proto or None, "src_port": src_port or None,
                      "dest_ip": dest_ip or None,
                      "dest_port": dest_port or None,
                      "target": target or None})
    return rules


def action_firewall(host, request):
    """Stock firewall3 zone view + rule CRUD on one node.

    status: zones (policies, read-only) + rules. add/remove: `rule`
    sections by name; src is checked against the node's real zone names
    device-side. The reload rebuilds the rule set — a brief blip on a
    gateway node. Zone policies are not editable here by design.
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        with open_transport(host) as transport:
            output = run_with_retry(transport, FW_STATUS_SCRIPT, 30)
        return {"experimental": True,
                "zones": _fw_zones_from(output),
                "rules": _fw_rules_from(output),
                "note": "zone policies are read-only here by design (a WAN "
                        "input mistake locks you out); rules are stock "
                        "firewall3 sections"}
    if command == "add":
        name = _fw_name(request.get("name"))
        src = (request.get("src") or "").strip()
        if not FW_ZONE_RE.fullmatch(src):
            raise ActionError("src must be a zone name like lan or wan")
        proto = _fw_proto(request.get("proto"))
        target = (request.get("target") or "").strip().upper()
        if target not in FW_TARGETS:
            raise ActionError("target must be ACCEPT, DROP or REJECT")
        src_ip = _fw_ip(request.get("src_ip"), "src_ip")
        dest_ip = _fw_ip(request.get("dest_ip"), "dest_ip")
        src_port = (_port_fwd_port(request.get("src_port"), "src_port")
                    if (request.get("src_port") or "").strip() else None)
        dest_port = (_port_fwd_port(request.get("dest_port"), "dest_port")
                     if (request.get("dest_port") or "").strip() else None)
        sets = ['uci set $SEC.name=%s' % name,
                'uci set $SEC.src=%s' % src,
                'uci set $SEC.proto=%s' % proto,
                'uci set $SEC.target=%s' % target]
        if src_ip:
            sets.append('uci set $SEC.src_ip=%s' % src_ip)
        if dest_ip:
            sets.append('uci set $SEC.dest_ip=%s' % dest_ip)
        if src_port:
            sets.append('uci set $SEC.src_port=%s' % src_port)
        if dest_port:
            sets.append('uci set $SEC.dest_port=%s' % dest_port)
        script = (
            'ZONES="$(uci show firewall 2>/dev/null | grep "=zone$" '
            '| cut -d= -f1 | while read Z; do uci -q get $Z.name; done)"\n'
            'echo "$ZONES" | grep -qx "%s" || { echo "RC|422"; exit 0; }\n'
            'uci add firewall rule\n'
            'SEC=firewall.@rule[-1]\n' % src
            + "\n".join(sets) + "\n"
            + 'uci commit firewall\n'
              '/etc/init.d/firewall restart >/dev/null 2>&1\n'
              'echo "RC|$?"\n'
              'echo "NAME|$(uci -q get $SEC.name)"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 60)
        found = _marker_fields(output)
        if found.get("RC") == "422":
            raise ActionError("src %r is not a zone on this node" % src)
        if found.get("NAME") != name:
            raise ActionError("the rule did not take (readback %r)"
                              % found.get("NAME"))
        return {"experimental": True, "added": name, "src": src,
                "proto": proto, "target": target,
                "rc": int(found["RC"])
                if found.get("RC", "").lstrip("-").isdigit() else None,
                "note": "rule added and the firewall rules reloaded (a "
                        "brief blip on a gateway node)"}
    if command == "remove":
        name = _fw_name(request.get("name"))
        script = (
            'FOUND=""\n'
            'for SEC in $(uci show firewall 2>/dev/null | grep "=rule$" '
            '| cut -d= -f1); do\n'
            '  [ "$(uci -q get $SEC.name)" = "%s" ] && FOUND=$SEC && break\n'
            'done\n'
            'if [ -z "$FOUND" ]; then echo "RC|404"; exit 0; fi\n'
            'uci delete $FOUND\n'
            'uci commit firewall\n'
            '/etc/init.d/firewall restart >/dev/null 2>&1\n'
            'echo "RC|$?"\n'
            'echo "REMOVED|$FOUND"\n' % name
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 60)
        found = _marker_fields(output)
        if found.get("RC") == "404":
            raise ActionError("no rule named %r on this node" % name)
        return {"experimental": True, "removed": name,
                "section": found.get("REMOVED") or None,
                "rc": int(found["RC"])
                if found.get("RC", "").lstrip("-").isdigit() else None,
                "note": "rule removed and the firewall rules reloaded"}
    raise ActionError("command must be status, add or remove")


# --- qos status (read-only v1) -------------------------------------------------
#
# RE 2026-12-09 (engine source read on the device): the QoS stack is
# gateway-role gated — /etc/init.d/qos's is_qos_necessary() returns 0
# in AP mode, and client_speed_limit only starts in Router mode on the
# main AP role. HTB is rooted on br-lan (classes WAN=1/LAN=2 x
# LOW/HIGH); rates come from profile.@qos rUpband/rDownband in
# /etc/profile.d (default 984400 kbps — written by the app/cloud sync;
# no device-side writer found). Per-app categories live in
# qos.custom_detail (game/chat/surf/download/media); the per-client
# engine (core_csl.sh, root class 3) reads qos_v2.settings; the
# bandwidth_control daemon does automatic threshold control
# (/etc/bwctl.json, ubus bw_up/bw_down/bw_debug). v1 is READ-ONLY:
# the write paths are cloud-sync-managed — writing them risks sync
# fights, and the CSL semantics need more RE. Write controls: v2.

QOS_STATUS_SCRIPT = (
    'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
    'echo "DEVROLE|$(uci -q get bind_device_list.$(getfirm DEV_ID).role '
    '2>/dev/null)"\n'
    'echo "PROFILE_UP|$(uci -c /etc/profile.d -q get profile.@qos[0].rUpband)"\n'
    'echo "PROFILE_DOWN|$(uci -c /etc/profile.d -q get '
    'profile.@qos[0].rDownband)"\n'
    'echo "PROFILE_BYAPP|$(uci -c /etc/profile.d -q get '
    'profile.@qos[0].by_app)"\n'
    'echo "QOS_MODE|$(uci -q get qos.qos_mode.mode)"\n'
    'echo "CEIL_UP|$(uci -q get qos.ceil.upband)"\n'
    'echo "CEIL_DOWN|$(uci -q get qos.ceil.downband)"\n'
    'echo "CEIL_USERSET|$(uci -q get qos.ceil.user_set)"\n'
    'echo "CD_GAME|$(uci -q get qos.custom_detail.game)"\n'
    'echo "CD_CHAT|$(uci -q get qos.custom_detail.chat)"\n'
    'echo "CD_SURF|$(uci -q get qos.custom_detail.surf)"\n'
    'echo "CD_DOWNLOAD|$(uci -q get qos.custom_detail.download)"\n'
    'echo "CD_MEDIA|$(uci -q get qos.custom_detail.media)"\n'
    'echo "V2_ENABLE|$(uci -q get qos_v2.settings.enable)"\n'
    'echo "V2_UP_BAND|$(uci -q get qos_v2.settings.up_band)"\n'
    'echo "V2_DOWN_BAND|$(uci -q get qos_v2.settings.down_band)"\n'
    'echo "V2_UP_UNIT|$(uci -q get qos_v2.settings.up_unit)"\n'
    'echo "V2_DOWN_UNIT|$(uci -q get qos_v2.settings.down_unit)"\n'
    'echo "CSL_LINES|$(uci show client_speed_limit 2>/dev/null | wc -l)"\n'
    'echo "BC_RUNNING|$(ps w | grep "[b]andwidth_control" | head -1)"\n'
    'echo "BC_THRESHOLDS|$(head -c 400 /etc/bwctl.json 2>/dev/null '
    '| tr "\\n\\t" "  " | tr -s " ")"\n'
    'echo "TC|$(tc qdisc show dev br-lan 2>/dev/null | head -2 '
    '| tr "\\n" ";")"\n'
    'echo "TCCLASSES|$(tc class show dev br-lan 2>/dev/null | head -3 '
    '| tr "\\n" ";")"\n'
    'echo "QOSCRON|$(grep -l qos_check /etc/crontabs/* 2>/dev/null '
    '| head -1)"\n'
)

QOS_THRESHOLD_KEYS = ("begin_time", "end_time", "time_interval",
                      "cli_flow_threshold", "wan_flow_threshold",
                      "satisfy_times", "nums_of_5g_client",
                      "sta_internal_traffic")


def action_qos_status(host, request):
    """Read-only QoS readout for one node (v1 — see the section note)."""
    with open_transport(host) as transport:
        output = run_with_retry(transport, QOS_STATUS_SCRIPT, 45)
    found = {}
    for line in output.splitlines():
        key, sep, value = line.partition("|")
        if sep and key.isupper():
            found[key] = value.strip()

    def as_int(key):
        try:
            return int(found.get(key, ""))
        except ValueError:
            return None

    thresholds = {}
    for key in QOS_THRESHOLD_KEYS:
        match = re.search(r'"%s"\s*:\s*(\d+)' % key,
                          found.get("BC_THRESHOLDS", ""))
        if match:
            thresholds[key] = int(match.group(1))

    def split_lines(key):
        return [part.strip() for part in found.get(key, "").split(";")
                if part.strip()]

    sysmode = found.get("SYSMODE") or "?"
    return {
        "experimental": True,
        "sysmode": sysmode,
        "device_role": found.get("DEVROLE") or None,
        "bandwidth": {"up_kbps": as_int("PROFILE_UP"),
                      "down_kbps": as_int("PROFILE_DOWN"),
                      "by_app": found.get("PROFILE_BYAPP") or None},
        "qos": {"mode": found.get("QOS_MODE") or None,
                "ceil_up_kbps": as_int("CEIL_UP"),
                "ceil_down_kbps": as_int("CEIL_DOWN"),
                "ceil_user_set": found.get("CEIL_USERSET") or None,
                "categories": {
                    "game": found.get("CD_GAME") or None,
                    "chat": found.get("CD_CHAT") or None,
                    "surf": found.get("CD_SURF") or None,
                    "download": found.get("CD_DOWNLOAD") or None,
                    "media": found.get("CD_MEDIA") or None}},
        "csl": {"enable": found.get("V2_ENABLE") or None,
                "up_band": as_int("V2_UP_BAND"),
                "down_band": as_int("V2_DOWN_BAND"),
                "up_unit": found.get("V2_UP_UNIT") or None,
                "down_unit": found.get("V2_DOWN_UNIT") or None,
                "config_lines": as_int("CSL_LINES")},
        "bandwidth_control": {"running": bool(found.get("BC_RUNNING")),
                              "thresholds": thresholds},
        "shaping": {"qdisc": split_lines("TC"),
                    "classes": split_lines("TCCLASSES")},
        "qos_cron": bool(found.get("QOSCRON")),
        "note": ("read-only v1 (the write paths are cloud-sync-managed — "
                 "write controls are v2). QoS and the per-client limits "
                 "only run in Router (gateway) mode; this node is '%s'."
                 % sysmode if sysmode != "Router" else
                 "read-only v1 (the write paths are cloud-sync-managed — "
                 "write controls are v2)."),
    }


# --- qos set (v2 — bandwidth write) -------------------------------------------
#
# RE 2026-12-09 (engine source read on the device): the tc engine
# (core_qos.sh:63) reads the line rate from profile.@qos[0].rUpband /
# rDownband in /etc/profile.d (`uci -c /etc/profile.d`) and falls back
# to 984400 kbps when the value is not numeric — so that is the one QoS
# figure cleanly writable device-side. The app categories
# (qos.custom_detail), qos_mode and the CSL (qos_v2.settings) are NOT
# read by anything in /lib/qos; a DPI/cloud component outside the tc
# engine consumes them, so writing them device-side is unverified and
# risks the cloud-sync fight — deferred until a v3 REs that consumer.
# Apply path = the radio_knobs pattern: write + commit +
# `/etc/init.d/qos reload` (is_qos_necessary gates it: a no-op on AP/RE
# nodes, re-programs tc on a gateway) + stored-value readback; drift
# fails loudly.

QOS_BANDWIDTH_RANGE = (1000, 10000000)  # kbps — 1 Mbps .. 10 Gbps


def _qos_bandwidth(value, label):
    """Validate one requested line-rate figure (kbps); None keeps it."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    low, high = QOS_BANDWIDTH_RANGE
    return str(bounded_int(text, low, high, label))


def action_qos_set(host, request):
    """Write the QoS line rate (profile.qos rUpband/rDownband) and KEEP it.

    v2 of the QoS feature — the radio_knobs pattern (write, commit,
    reload, stored-value readback, drift fails loudly). Bandwidth is the
    one QoS figure the tc engine reads device-side; the app categories,
    mode and per-client limits are DPI/cloud-consumed and are NOT
    written here (see the section note).
    """
    wanted = {}
    up = _qos_bandwidth(request.get("up_kbps"), "up_kbps")
    down = _qos_bandwidth(request.get("down_kbps"), "down_kbps")
    if up is not None:
        wanted["rUpband"] = up
    if down is not None:
        wanted["rDownband"] = down
    if not wanted:
        raise ActionError("nothing to set — provide up_kbps and/or "
                          "down_kbps as integer kilobits per second")

    with open_transport(host) as transport:
        found = _marker_fields(run_with_retry(transport, (
            'echo "UP|$(uci -c /etc/profile.d -q get profile.@qos[0].rUpband)"\n'
            'echo "DOWN|$(uci -c /etc/profile.d -q get profile.@qos[0].rDownband)"\n'
            'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
            'echo "ROLE|$(uci -q get bind_device_list.$(getfirm DEV_ID).role '
            '2>/dev/null)"\n'), 45))
        before = {"up_kbps": found.get("UP"), "down_kbps": found.get("DOWN")}
        script = []
        if "rUpband" in wanted:
            script.append("uci -c /etc/profile.d set "
                          "profile.@qos[0].rUpband='%s'\n" % wanted["rUpband"])
        if "rDownband" in wanted:
            script.append("uci -c /etc/profile.d set "
                          "profile.@qos[0].rDownband='%s'\n"
                          % wanted["rDownband"])
        script.append("uci -c /etc/profile.d commit profile\n")
        script.append('echo "WRITE_RC|$?"\n')
        # Apply: the vendor init re-programs tc on a gateway node; on
        # AP/RE is_qos_necessary() is 0 and the reload is a no-op. It
        # backgrounds `pc restart`, so it returns promptly either way.
        script.append("/etc/init.d/qos reload >/dev/null 2>&1\n")
        script.append('echo "RELOAD_RC|$?"\n')
        if "rUpband" in wanted:
            script.append('echo "RB_UP|$(uci -c /etc/profile.d -q get '
                          'profile.@qos[0].rUpband)"\n')
        if "rDownband" in wanted:
            script.append('echo "RB_DOWN|$(uci -c /etc/profile.d -q get '
                          'profile.@qos[0].rDownband)"\n')
        marks = _marker_fields(run_with_retry(transport, "".join(script), 90))
        if marks.get("WRITE_RC") != "0":
            raise ActionError("the bandwidth write did not commit (rc %s)"
                              % marks.get("WRITE_RC"))
        after = {}
        if "rUpband" in wanted:
            after["rUpband"] = marks.get("RB_UP")
        if "rDownband" in wanted:
            after["rDownband"] = marks.get("RB_DOWN")
        drifted = [(key, wanted[key], after.get(key)) for key in wanted
                   if after.get(key) != wanted[key]]
        if drifted:
            raise ActionError(
                "the stored line rate drifted after the write (vendor "
                "resync?): %s"
                % ", ".join("%s wants %r, stored %r" % item
                            for item in drifted))
        sysmode = found.get("SYSMODE") or "?"
        role = found.get("ROLE") or "?"
        reload_rc = marks.get("RELOAD_RC")

    if sysmode == "Router" and role != "RE":
        gate = ("this node is a gateway, so the reload re-programmed the "
                "shaper with the new rate")
    else:
        gate = ("this node is '%s/%s', so QoS shaping does not run here "
                "(the vendor init is gateway-gated) — the values are "
                "stored, and a gateway node applies them on its next "
                "reload" % (sysmode, role))
    return {
        "experimental": True, "applied": True,
        "bandwidth": {"before": before,
                      "after": {"up_kbps": after.get("rUpband"),
                                "down_kbps": after.get("rDownband")}},
        "sysmode": sysmode, "role": role, "reload_rc": reload_rc,
        "note": ("Line rate written to profile.qos and read back. %s The "
                 "vendor cloud/app may overwrite the rate on resync, and "
                 "/etc is RAM on this firmware, so the value resets at "
                 "reboot (no persistence in v2). The app categories, mode "
                 "and per-client limits are deliberately NOT written — the "
                 "tc engine does not read them (a DPI/cloud component "
                 "does); a later version will." % gate),
    }


# --- dhcp reservations (vendor smartip/udhcpd static-lease path) ---------------
#
# RE 2026-12-09 (engine source read on the device): reservations are
# `config reservation` sections in the `dhcp_reservation` UCI file with
# enable="on" (the literal word), mac (colon form — the vendor default
# static_lease_mac="00:00:00:00:00:00") and ip. /usr/sbin/
# smartip_add_reservation_list (read in full) clears the static_lease
# lines from /tmp/udhcpd_<iface>.conf and appends one
# `static_lease <mac> <ip>` per enabled reservation; the ip passes
# through get_static_ip_addr, which remaps the HOST portion onto the
# runtime LAN subnet (lanip/mask from smartip_sync) — cloud-resilient.
# The base conf (start/end/dns/router/subnet/interface/lease_file/
# pidfile) comes from /etc/init.d/smartip's generate_udhcps_conf, which
# calls the same add_reservation_list at its end. The vendor's reload
# path only sends `ubus send smartip '{"action":2, "status":20}'`
# ("only notify smartip dhcp server config change"); the udhcpd-restart
# code there is commented out — the running smartipd reacts to the
# notify. smartipd runs even in AP mode (-t lan -S); udhcpd does not —
# the serving effect needs a gateway-mode node (the UPnP/DDNS snag
# family). MACs are accepted dashed or coloned and stored coloned.

DHCP_RESV_MAC_RE = re.compile(r"([0-9a-fA-F]{2}[:\-]){5}[0-9a-fA-F]{2}")
DHCP_RESV_IP_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
DHCP_RESV_APPLY = (
    '/usr/sbin/smartip_add_reservation_list add_reservation lan\n'
    'ubus send smartip \'{"action":2, "status":20}\'\n'
)
DHCP_RESV_LIST_SCRIPT = (
    'echo "RESV|$(uci show dhcp_reservation 2>/dev/null | tr \'\\n\' \';\')"\n'
    'echo "CONF|$(grep -c static_lease /tmp/udhcpd_lan.conf '
    '2>/dev/null || echo 0)"\n'
    'echo "SMARTIPD|$(ps w | grep \'[s]martipd\' | head -1)"\n'
    'echo "UDHCPD|$(ps w | grep \'[u]dhcpd\' | head -1)"\n'
)


def _dhcp_resv_mac(value):
    value = (value or "").strip()
    if not DHCP_RESV_MAC_RE.fullmatch(value):
        raise ActionError("mac must be a MAC address (aa:bb:... or "
                          "aa-bb-...)")
    return value.lower().replace("-", ":")


def _dhcp_resv_ip(value):
    value = (value or "").strip()
    if not DHCP_RESV_IP_RE.fullmatch(value):
        raise ActionError("ip must be an IPv4 address")
    if any(int(part) > 255 for part in value.split(".")):
        raise ActionError("ip has an octet over 255")
    return value


def _dhcp_resv_sections(lines):
    """Parse `uci show dhcp_reservation` lines into reservation records."""
    sections = {}
    for line in lines:
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        parts = key.split(".")
        if len(parts) != 3 or not parts[0] == "dhcp_reservation":
            continue
        record = sections.setdefault(parts[1], {})
        record[parts[2]] = value.strip().strip("'\"")
    return [{"section": name, **fields}
            for name, fields in sorted(sections.items())]


def action_dhcp_reservations(host, request):
    """List, add or remove DHCP reservations on one node.

    Vendor path: dhcp_reservation UCI sections (enable=on, mac, ip) ->
    smartip_add_reservation_list rewrites the static_lease lines in
    /tmp/udhcpd_lan.conf -> the smartip config-change notify. MACs are
    stored coloned-lowercase (the vendor's static_lease form). Serving
    needs the gateway stack (udhcpd); elsewhere the config is stored
    and the conf updated, but nothing serves leases.
    """
    command = (request.get("command") or "list").strip()
    if command == "list":
        with open_transport(host) as transport:
            output = run_with_retry(transport, DHCP_RESV_LIST_SCRIPT, 30)
        found = _marker_fields(output)
        reservations = _dhcp_resv_sections(found.get("RESV", "").split(";"))
        udhcpd_running = bool(found.get("UDHCPD"))
        note = ("the vendor static-lease path (dhcp_reservation -> "
                "smartip_add_reservation_list -> /tmp/udhcpd_lan.conf)")
        if not udhcpd_running:
            note += ("; udhcpd is not running here — serving needs the "
                     "gateway stack, the config is stored regardless")
        return {"experimental": True, "reservations": reservations,
                "conf_static_lines": as_int_or_none(
                    found.get("CONF")),
                "smartipd_running": bool(found.get("SMARTIPD")),
                "udhcpd_running": udhcpd_running,
                "note": note}
    if command == "add":
        mac = _dhcp_resv_mac(request.get("mac"))
        ip = _dhcp_resv_ip(request.get("ip"))
        script = (
            'uci add dhcp_reservation reservation\n'
            'SEC=dhcp_reservation.@reservation[-1]\n'
            'uci set $SEC.enable=on\n'
            'uci set $SEC.mac=%s\n'
            'uci set $SEC.ip=%s\n'
            'uci commit dhcp_reservation\n' % (mac, ip)
            + DHCP_RESV_APPLY
            + 'echo "RC|$?"\n'
              'echo "MAC|$(uci -q get $SEC.mac)"\n'
              'echo "CONF|$(grep -c "%s" /tmp/udhcpd_lan.conf '
              '2>/dev/null || echo 0)"\n' % mac
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 45)
        found = _marker_fields(output)
        if found.get("MAC") != mac:
            raise ActionError("the reservation did not take (readback %r)"
                              % found.get("MAC"))
        try:
            conf_hits = int(found.get("CONF", "0"))
        except ValueError:
            conf_hits = 0
        if conf_hits < 1:
            raise ActionError("the static_lease line did not appear in "
                              "/tmp/udhcpd_lan.conf")
        return {"experimental": True, "added": mac, "mac": mac, "ip": ip,
                "rc": int(found["RC"])
                if found.get("RC", "").lstrip("-").isdigit() else None,
                "note": "reservation %s -> %s stored; the DHCP conf was "
                        "updated and smartip notified" % (mac, ip)}
    if command == "remove":
        mac = _dhcp_resv_mac(request.get("mac"))
        script = (
            'FOUND=""\n'
            'for SEC in $(uci show dhcp_reservation 2>/dev/null '
            '| grep "=reservation$" | cut -d= -f1); do\n'
            '  [ "$(uci -q get $SEC.mac)" = "%s" ] && FOUND=$SEC && break\n'
            'done\n'
            'if [ -z "$FOUND" ]; then echo "RC|404"; exit 0; fi\n'
            'uci delete $FOUND\n'
            'uci commit dhcp_reservation\n' % mac
            + DHCP_RESV_APPLY
            + 'echo "CONF|$([ "$(grep -c "%s" /tmp/udhcpd_lan.conf '
              '2>/dev/null)" = "0" ] && echo CLEAN || echo STUCK)"\n' % mac
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 45)
        found = _marker_fields(output)
        if found.get("RC") == "404":
            raise ActionError("no reservation for %s on this node" % mac)
        if found.get("CONF") != "CLEAN":
            raise ActionError("the static_lease line is still in "
                              "/tmp/udhcpd_lan.conf (%r)"
                              % found.get("CONF"))
        return {"experimental": True, "removed": mac,
                "note": "reservation %s removed; the DHCP conf was "
                        "updated and smartip notified" % mac}
    raise ActionError("command must be list, add or remove")


def as_int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- openvpn (vendor cert pipeline + stock init) --------------------------------
#
# RE 2026-12-09 (docs/openvpn-re.md, everything read on the device):
# the stock OpenWrt openvpn init is gated on Router+AP role (the
# gateway family); /etc is ramfs (WIPED at boot), so arranged certs are
# runtime-only — the durable copy lives in /data/openvpn and the
# boot-restore hook rides the v3.4 factory tree. The vendor cert
# pipeline (build-ovpn-crt, EasyRSA3) was PROVEN live: rebuild -> the
# six expected files in /tmp/etc/openvpn + cert_ready=yes; client_config
# runs on EVERY invocation and builds /etc/openvpn/client.conf (the
# embedded .ovpn; remote from DDNS or WAN IP) — correct order: rebuild
# -> arrange into /etc/openvpn -> re-run. Inbound udp/1194 hits the wan
# zone INPUT DROP: enable adds the deco-openvpn accept rule. The
# vendor NVRAM cert path is the app-side mechanism — bypassed (the init
# only touches NVRAM when ca.crt is missing).

OPENVPN_DIR = "/etc/openvpn"
OPENVPN_DATA_DIR = "/data/openvpn"
OPENVPN_CERT_FILES = ("ca.crt", "server.crt", "server.key",
                      "dh1024.pem", "client.crt", "client.key")
OPENVPN_FW_RULE = "deco-openvpn"
OPENVPN_PRECONDITION = "regenerate the certificates first (command=regen)"


def _openvpn_file_map(value):
    files = {}
    for pair in (value or "").split():
        name, sep, state = pair.partition(":")
        if sep:
            files[name] = state == "yes"
    return files


def action_openvpn(host, request):
    """Vendor OpenVPN server management for one node.

    See docs/openvpn-re.md for the full mechanism. enable requires
    arranged certs (RC|412 otherwise) and adds the deco-openvpn
    firewall accept rule; on non-gateway nodes the vendor init's role
    gate keeps the service down and the note says so honestly.
    """
    command = (request.get("command") or "status").strip()
    if command == "status":
        script = (
            'echo "ENABLED|$(uci -q get openvpn.server.enabled)"\n'
            'echo "CERT_READY|$(uci -q get openvpn.settings.cert_ready)"\n'
            'echo "PORT|$(uci -q get openvpn.server.port)"\n'
            'echo "SERVER_NET|$(uci -q get openvpn.server.server)"\n'
            'echo "PROTO|$(uci -q get openvpn.server.proto)"\n'
            'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
            'echo "ROLE|$(uci -q get bind_device_list.$(getfirm DEV_ID).role '
            '2>/dev/null)"\n'
            'echo "RUNNING|$(ps w | grep "[o]penvpn" | head -1)"\n'
            'echo "LOGINS|$(uci show openvpn 2>/dev/null | grep -c "=login")"\n'
            'echo "ETC_FILES|$(for f in ca.crt server.crt server.key '
            'dh1024.pem client.crt client.key client.conf; do '
            '[ -s %s/$f ] && printf "%%s:yes " "$f" '
            '|| printf "%%s:no " "$f"; done)"\n'
            'echo "DATA_FILES|$(for f in ca.crt server.crt server.key '
            'dh1024.pem client.crt client.key; do '
            '[ -s %s/$f ] && printf "%%s:yes " "$f" '
            '|| printf "%%s:no " "$f"; done)"\n'
            % (OPENVPN_DIR, OPENVPN_DATA_DIR)
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 30)
        found = _marker_fields(output)
        etc_files = _openvpn_file_map(found.get("ETC_FILES"))
        data_files = _openvpn_file_map(found.get("DATA_FILES"))
        running = bool(found.get("RUNNING"))
        sysmode = found.get("SYSMODE") or "?"
        role = found.get("ROLE") or "?"
        if not running and (sysmode != "Router" or role != "AP"):
            note = ("the vendor init only starts the server on a gateway "
                    "node (Router mode, main AP role); this node is "
                    "'%s/%s', so the service stays down here by design"
                    % (sysmode, role))
        elif running:
            note = "the server process is running"
        else:
            note = "the server is enabled but not running — check the init"
        return {
            "experimental": True,
            "enabled": found.get("ENABLED") == "on",
            "cert_ready": found.get("CERT_READY") == "yes",
            "port": found.get("PORT") or None,
            "server_net": found.get("SERVER_NET") or None,
            "proto": found.get("PROTO") or None,
            "sysmode": sysmode,
            "role": role,
            "running": running,
            "logins": int(found.get("LOGINS") or 0),
            "etc_files": etc_files,
            "data_files": data_files,
            "note": note,
        }
    if command == "regen":
        copies = " ".join("/tmp/etc/openvpn/%s" % name
                          for name in OPENVPN_CERT_FILES)
        script = (
            # The vendor script mkdir's WITHOUT -p (it assumes /tmp/etc
            # exists — the app flow creates it; we cannot) and easyrsa
            # init-pki would prompt on an existing pki, so scratch is
            # cleared first and the parent guaranteed.
            'rm -rf /tmp/pki /tmp/etc/openvpn /tmp/cert_generate.status\n'
            'mkdir -p /tmp/etc\n'
            'cd /tmp && build-ovpn-crt rebuild >/dev/null 2>&1\n'
            '[ -s /tmp/etc/openvpn/ca.crt ] || { echo "GEN_RC|1"; exit 0; }\n'
            'cp %s %s/\n'
            'chmod 600 %s/server.key %s/client.key\n'
            'mkdir -p %s\n'
            'cp %s %s/\n'
            'chmod 600 %s/server.key %s/client.key\n'
            'cd /tmp && build-ovpn-crt >/dev/null 2>&1\n'
            'echo "GEN_RC|0"\n'
            'echo "CERT_READY|$(uci -q get openvpn.settings.cert_ready)"\n'
            'echo "CA_PRESENT|$([ -s %s/ca.crt ] && echo yes || echo no)"\n'
            'echo "CONF_SIZE|$(wc -c < %s/client.conf 2>/dev/null '
            '|| echo 0)"\n'
            % (copies, OPENVPN_DIR, OPENVPN_DIR, OPENVPN_DIR,
               OPENVPN_DATA_DIR, copies, OPENVPN_DATA_DIR,
               OPENVPN_DATA_DIR, OPENVPN_DATA_DIR,
               OPENVPN_DIR, OPENVPN_DIR)
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 120)
        found = _marker_fields(output)
        if found.get("GEN_RC") != "0":
            raise ActionError("certificate generation failed "
                              "(build-ovpn-crt rebuild)")
        if found.get("CA_PRESENT") != "yes":
            raise ActionError("ca.crt did not land in %s" % OPENVPN_DIR)
        try:
            conf_size = int(found.get("CONF_SIZE", "0"))
        except ValueError:
            conf_size = 0
        if conf_size <= 500:
            raise ActionError("client.conf looks like a stub (%s bytes) — "
                              "the arrange/re-run order broke" % conf_size)
        return {
            "experimental": True, "regenerated": True,
            "cert_ready": found.get("CERT_READY") == "yes",
            "conf_size": conf_size,
            "note": "certificates generated (EasyRSA3), arranged into "
                    "%s and copied to %s (durable; the boot-restore hook "
                    "rides v3.4); client.conf rebuilt from them"
                    % (OPENVPN_DIR, OPENVPN_DATA_DIR),
        }
    if command in ("enable", "disable"):
        enable = command == "enable"
        if enable:
            head = (
                '[ -s %s/ca.crt ] || { echo "RC|412"; exit 0; }\n'
                'uci set openvpn.server.enabled=on\n'
                'uci commit openvpn\n' % OPENVPN_DIR
            )
            service = ('/etc/init.d/openvpn enable >/dev/null 2>&1\n'
                       '/etc/init.d/openvpn start >/dev/null 2>&1\n')
        else:
            head = (
                'uci set openvpn.server.enabled=off\n'
                'uci commit openvpn\n'
            )
            service = ('/etc/init.d/openvpn stop >/dev/null 2>&1\n'
                       '/etc/init.d/openvpn disable >/dev/null 2>&1\n')
        rule_cleanup = (
            'for SEC in $(uci show firewall 2>/dev/null | grep "=rule$" '
            '| cut -d= -f1); do\n'
            '  [ "$(uci -q get $SEC.name)" = "%s" ] && uci delete $SEC\n'
            'done\n' % OPENVPN_FW_RULE
        )
        if enable:
            rule_add = (
                'uci add firewall rule\n'
                'SEC=firewall.@rule[-1]\n'
                'uci set $SEC.name=%s\n'
                'PORTV=$(uci -q get openvpn.server.port)\n'
                '[ -n "$PORTV" ] || PORTV=1194\n'
                'uci set $SEC.src=wan\n'
                'uci set $SEC.proto=udp\n'
                'uci set $SEC.dest_port=$PORTV\n'
                'uci set $SEC.target=ACCEPT\n'
                'uci commit firewall\n' % OPENVPN_FW_RULE
            )
        else:
            rule_add = 'uci commit firewall\n'
        script = (
            head + rule_cleanup + rule_add + service
            + 'echo "RC|$?"\n'
              'echo "ENABLED|$(uci -q get openvpn.server.enabled)"\n'
              'echo "RUNNING|$(ps w | grep "[o]penvpn" | head -1)"\n'
              'echo "SYSMODE|$(uci -q get sysmode.sysmode.mode)"\n'
              'echo "ROLE|$(uci -q get bind_device_list.$(getfirm DEV_ID).'
              'role 2>/dev/null)"\n'
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 90)
        found = _marker_fields(output)
        if found.get("RC") == "412":
            raise ActionError(OPENVPN_PRECONDITION)
        expected = "on" if enable else "off"
        if found.get("ENABLED") != expected:
            raise ActionError("the openvpn config did not take (readback "
                              "%r)" % found.get("ENABLED"))
        running = bool(found.get("RUNNING"))
        sysmode = found.get("SYSMODE") or "?"
        role = found.get("ROLE") or "?"
        if enable:
            if running:
                note = ("server enabled and running; inbound udp is allowed "
                        "by the %s firewall rule" % OPENVPN_FW_RULE)
            elif sysmode != "Router" or role != "AP":
                note = ("config + firewall rule in place; the vendor init "
                        "only starts the server on a gateway node (Router "
                        "mode, main AP role) — this node is '%s/%s', so the "
                        "service stays down here by design" % (sysmode, role))
            else:
                note = "enabled on a gateway node but not running — check " \
                       "the init and the certs"
        else:
            note = "server disabled; the %s firewall rule was removed" \
                   % OPENVPN_FW_RULE
        return {
            "experimental": True, "enabled": enable, "running": running,
            "sysmode": sysmode, "role": role,
            "rc": int(found["RC"])
            if found.get("RC", "").lstrip("-").isdigit() else None,
            "note": note,
        }
    if command == "client_config":
        # The vendor busybox has NO base64 applet (verified 2026-12-09),
        # so the conf travels as numbered line markers — PEM and
        # directive lines contain no pipes, safe as marker values.
        script = (
            '[ -s %s/ca.crt ] || { echo "RC|412"; exit 0; }\n'
            'cd /tmp && build-ovpn-crt >/dev/null 2>&1\n'
            'echo "RC|$?"\n'
            'echo "CONF_LINES|$(wc -l < %s/client.conf 2>/dev/null '
            '|| echo 0)"\n'
            'i=0\n'
            'while IFS= read -r line || [ -n "$line" ]; do\n'
            '  echo "CONF$i|$line"\n'
            '  i=$((i+1))\n'
            'done < %s/client.conf\n'
            % (OPENVPN_DIR, OPENVPN_DIR, OPENVPN_DIR)
        )
        with open_transport(host) as transport:
            output = run_with_retry(transport, script, 60)
        found = _marker_fields(output)
        if found.get("RC") == "412":
            raise ActionError(OPENVPN_PRECONDITION)
        chunks = [found[key] for key in
                  sorted((k for k in found
                          if re.fullmatch(r"CONF\d+", k)),
                         key=lambda k: int(k[4:]))]
        config = "\n".join(chunks)
        if "<ca>" not in config or "</key>" not in config:
            raise ActionError("client.conf is incomplete — regenerate "
                              "(command=regen)")
        return {
            "experimental": True, "config": config, "size": len(config),
            "note": "the vendor client.conf (a standard .ovpn: embedded "
                    "ca/cert/key + remote from DDNS or WAN IP). One shared "
                    "client certificate — per-client certs are a later "
                    "version.",
        }
    raise ActionError("command must be status, regen, enable, disable or "
                      "client_config")


LOCAL_ACTIONS = {
    "dns_status": action_dns_status,
    "dns_add_domain": action_dns_add_domain,
    "dns_remove_domain": action_dns_remove_domain,
    "dns_restart": action_dns_restart,
    "dns_add_list": action_dns_add_list,
    "dns_update_list": action_dns_update_list,
    "dns_remove_list": action_dns_remove_list,
    "dns_set_list_enabled": action_dns_set_list_enabled,
    "dns_set_upstream": action_dns_set_upstream,
    "log_feed": action_log_feed,
}

ACTIONS = {
    "node_reboot": action_node_reboot,
    "client_block": action_client_block,
    "client_unblock": action_client_unblock,
    "radio_trial": action_radio_trial,
    "radio_apply": action_radio_apply,
    "radio_country": action_radio_country,
    "radio_knobs": action_radio_knobs,
    "ssid_toggle": action_ssid_toggle,
    "led_set": action_led_set,
    "wg_server": action_wg_server,
    "log_status": action_log_status,
    "log_ring": action_log_ring,
    "log_set_remote": action_log_set_remote,
    "reboot_schedule": action_reboot_schedule,
    "wifi_schedule": action_wifi_schedule,
    "traffic_stats": action_traffic_stats,
    "upnp": action_upnp,
    "ddns": action_ddns,
    "port_forward": action_port_forward,
    "firewall": action_firewall,
    "qos_status": action_qos_status,
    "qos_set": action_qos_set,
    "dhcp_reservations": action_dhcp_reservations,
    "openvpn": action_openvpn,
}


def handle(payload):
    try:
        request = json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError):
        return {"ok": False, "error": "invalid JSON"}
    if not isinstance(request, dict):
        return {"ok": False, "error": "request must be an object"}
    action = request.get("action")
    if action not in ACTIONS and action not in LOCAL_ACTIONS:
        return {"ok": False, "error": "unknown action"}
    if request.get("confirm") is not True:
        return {"ok": False, "error": "confirmation required"}
    if action in LOCAL_ACTIONS:
        # host-local (no node): the DNS suite lives on the console box
        try:
            with _action_lock:
                result = LOCAL_ACTIONS[action](request)
            return {"ok": True, "action": action, "node": None, "result": result}
        except ActionError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        nodes = load_nodes()
        node = request.get("node")
        if node not in nodes:
            raise ActionError("unknown node")
        with _action_lock:
            result = ACTIONS[action](nodes[node], request)
        return {"ok": True, "action": action, "node": node, "result": result}
    except ActionError as exc:
        return {"ok": False, "error": str(exc)}
    except DeviceError as exc:
        return {"ok": False, "error": "device error: %s" % exc}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def serve(socket_path, group_name):
    import grp  # Unix only; kept out of module import so the actions stay testable

    try:
        os.unlink(socket_path)
    except FileNotFoundError:
        pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(socket_path)
    os.chmod(socket_path, 0o660)
    if group_name:
        try:
            os.chown(socket_path, 0, grp.getgrnam(group_name).gr_gid)
        except KeyError:
            raise SystemExit("group %s does not exist" % group_name)
    server.listen(8)
    print("deco-control listening on %s" % socket_path, flush=True)
    while True:
        connection, _ = server.accept()
        with connection:
            try:
                payload = b""
                while len(payload) <= MAX_REQUEST:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    payload += chunk
                    if b"\n" in payload:
                        break
                response = handle(payload.strip() or b"")
                connection.sendall(json.dumps(response).encode() + b"\n")
            except Exception as exc:  # noqa: BLE001
                # A slow action can outlive the caller (the web side gives
                # up at CONTROL_TIMEOUT while the reload budget runs ~450 s):
                # the device-side change may still complete while the
                # response send fails on the closed socket. Losing a
                # connection must never kill the serving loop.
                print("deco-control: connection lost: %s: %s"
                      % (type(exc).__name__, exc), file=sys.stderr, flush=True)


def probe(socket_path):
    """Round-trip one deliberately unknown action; proves the service answers."""
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(5)
    try:
        connection.connect(socket_path)
        connection.sendall(b'{"action":"probe","node":"","confirm":true}\n')
        reply = connection.makefile("rb").readline()
    except OSError as exc:
        print("the control service is not answering on %s (%s) — check: "
              "systemctl status deco-control" % (socket_path, exc))
        return 1
    finally:
        connection.close()
    text = reply.decode("utf-8", errors="replace").strip()
    print(text or "(no reply)")
    return 0 if "unknown action" in text else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    parser.add_argument("--group", default=None)
    parser.add_argument("--probe", action="store_true",
                        help="send one unknown action and exit")
    args = parser.parse_args()
    if args.probe:
        raise SystemExit(probe(args.socket))
    os.makedirs(os.path.dirname(args.socket), exist_ok=True)
    serve(args.socket, args.group)


if __name__ == "__main__":
    main()
