#!/bin/sh
# install.sh — DecoDash on plain Debian (Raspberry Pi included).
#
#   sudo sh install.sh             install or refresh the dashboard
#   sudo sh install.sh --uninstall stop and remove it (keeps the config)
#
# Idempotent: re-run after `git pull` to refresh the code. Existing
# configuration in /etc/deco-monitor is never overwritten.
#
# What gets installed:
#   - the reachability collector (deco-monitor.service + .timer, 30 s)
#   - the dashboard web UI (deco-monitor-ui.service, port 8766)
#   - the publish drop-in + tmpfiles rule that connect the two
# The optional metrics exporter and the privileged control plane
# (radio, LEDs, WireGuard/OpenVPN servers, firewall, port forwarding,
# schedules, DHCP reservations) are NOT part of this script — see the
# README "Controls" and docs/setup.md for those.
set -eu

SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LIB=/usr/local/lib/deco-monitor
UILIB=/usr/local/lib/deco-monitor-ui
ETC=/etc/deco-monitor
UNITDIR=/etc/systemd/system
GROUP=deco-monitor-view
PORT=8766

die() { printf 'ERROR: %s\n' "$1" >&2; exit 1; }
say() { printf '%s\n' "$1"; }

[ "$(id -u)" -eq 0 ] || die "run me with sudo: sudo sh install.sh"

if [ "${1:-}" = "--uninstall" ]; then
    systemctl disable --now deco-monitor.timer deco-monitor-ui.service \
          deco-dnsmasq.service deco-stubby.service \
          deco-log-collector.service 2>/dev/null || true
    systemctl stop deco-monitor.service 2>/dev/null || true
    rm -f "$UNITDIR/deco-monitor.service" "$UNITDIR/deco-monitor.timer" \
          "$UNITDIR/deco-monitor-ui.service" \
          "$UNITDIR/deco-monitor.service.d/dashboard.conf" \
          "$UNITDIR/deco-dnsmasq.service" "$UNITDIR/deco-stubby.service" \
          "$UNITDIR/deco-log-collector.service" \
          /etc/tmpfiles.d/deco-monitor-view.conf
    rmdir "$UNITDIR/deco-monitor.service.d" 2>/dev/null || true
    rm -rf "$LIB" "$UILIB" /run/deco-monitor-view
    systemctl daemon-reload
    say "DecoDash removed. Configuration kept ($ETC, /etc/deco-dns, /var/lib/deco-log) — delete it yourself if unwanted."
    exit 0
fi

# --- prerequisites ---------------------------------------------------------
command -v python3 >/dev/null 2>&1 || \
    die "python3 is missing — on Debian/Raspberry Pi OS: sudo apt install python3"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || \
    die "python3 3.11+ is required (found: $(python3 --version 2>&1))"
command -v systemctl >/dev/null 2>&1 || die "systemd is required"

# --- uninstall hint ----------------------------------------------------------
say "Installing DecoDash (stdlib-only; no pip packages needed)"

# --- group + directories ------------------------------------------------------
getent group "$GROUP" >/dev/null 2>&1 || groupadd --system "$GROUP"
install -d -m 0755 "$LIB" "$UILIB" "$UILIB/web" "$ETC"

# --- code ---------------------------------------------------------------------
install -m 0644 "$SRC/src/deco_monitor.py" "$SRC/src/deco_probe.py" "$LIB/"
install -m 0644 "$SRC/src/deco_monitor_web.py" "$SRC/src/deco_plan.py" "$UILIB/"
cp -a "$SRC/src/web/." "$UILIB/web/"
chmod -R a+rX "$UILIB/web"

# --- systemd units ------------------------------------------------------------
install -m 0644 "$SRC/deploy/systemd/deco-monitor.service" "$SRC/deploy/systemd/deco-monitor.timer" \
    "$SRC/deploy/systemd/deco-monitor-ui.service" "$UNITDIR/"
install -d -m 0755 "$UNITDIR/deco-monitor.service.d"
install -m 0644 "$SRC/deploy/systemd/deco-monitor-dashboard.conf" \
    "$UNITDIR/deco-monitor.service.d/dashboard.conf"
install -m 0644 "$SRC/deploy/systemd/deco-monitor-view.tmpfiles" /etc/tmpfiles.d/deco-monitor-view.conf
systemd-tmpfiles --create /etc/tmpfiles.d/deco-monitor-view.conf || \
    die "could not create /run/deco-monitor-view with systemd-tmpfiles"

# --- configuration (created once, never overwritten) --------------------------
if [ ! -f "$ETC/nodes.json" ]; then
    printf 'Main Deco node IPv4 address (blank = example config): '
    read -r NODE_IP || NODE_IP=""
    if [ -n "$NODE_IP" ] && ! python3 -Es -c '
import sys
sys.path.insert(0, sys.argv[1])
from deco_monitor import ipv4
try:
    ipv4(sys.argv[2])
except ValueError:
    sys.exit(1)
' "$LIB" "$NODE_IP"; then
        say "  (expected a unicast IPv4 address — using the example config)"
        NODE_IP=""
    fi
    if [ -n "$NODE_IP" ]; then
        printf '{\n  "nodes": [\n    {"name": "main", "address": "%s", "check": "http"}\n  ]\n}\n' \
            "$NODE_IP" > "$ETC/nodes.json"
        say "  wrote $ETC/nodes.json (main = $NODE_IP)"
    else
        install -m 0644 "$SRC/examples/nodes.json" "$ETC/nodes.json"
        say "  wrote $ETC/nodes.json from the example — edit it with your nodes' IPs"
    fi
fi

# LAN address detection (shared by dashboard.env and the DNS suite)
DEFAULT_ROUTE=$(ip -4 route show default 2>/dev/null | head -1)
ROUTE_SRC=$(printf '%s\n' "$DEFAULT_ROUTE" |
    awk '{for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit }}')
ROUTE_DEV=$(printf '%s\n' "$DEFAULT_ROUTE" |
    awk '{for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit }}')
LAN_CIDR=$(ip -4 -o addr show scope global 2>/dev/null |
    awk -v src="$ROUTE_SRC" -v dev="$ROUTE_DEV" '
        NR == 1 { fallback = $4 }
        $2 == dev && !on_dev { on_dev = $4 }
        src != "" && index($4, src "/") == 1 && (!dev || $2 == dev) { preferred = $4; exit }
        END { print preferred ? preferred : (on_dev ? on_dev : fallback) }
    ')
if [ -n "$LAN_CIDR" ]; then
    BIND_ADDR=${LAN_CIDR%/*}
    NETWORK=$(python3 -c 'import ipaddress, sys; print(ipaddress.IPv4Interface(sys.argv[1]).network)' "$LAN_CIDR") ||
        die "could not determine the LAN network from $LAN_CIDR"
else
    BIND_ADDR="127.0.0.1"
    NETWORK="127.0.0.0/8"
    say "  note: no LAN IPv4 address found — binding to localhost only"
fi

if [ ! -f "$ETC/dashboard.env" ]; then
    HOST_NAME=$(hostname -s 2>/dev/null || printf 'decodash')
    cat > "$ETC/dashboard.env" <<EOF
DECO_DASHBOARD_BIND=$BIND_ADDR
DECO_DASHBOARD_NETWORK=$NETWORK
DECO_DASHBOARD_NAME=$HOST_NAME
EOF
    chmod 0644 "$ETC/dashboard.env"
    say "  wrote $ETC/dashboard.env (bind $BIND_ADDR, allow $NETWORK)"
fi

GENERATED_PASSWORD=""
if [ ! -f "$ETC/dashboard-login.json" ]; then
    PASSWORD=""
    if [ -t 0 ]; then
        printf 'Dashboard password (min 8 chars): '
        TTY_STATE=$(stty -g) || die "could not read terminal settings"
        trap 'stty "$TTY_STATE"' 0
        trap 'exit 129' HUP
        trap 'exit 130' INT
        trap 'exit 143' TERM
        stty -echo
        read -r PASSWORD || PASSWORD=""
        printf '\nRepeat: '
        REPEAT=""
        read -r REPEAT || REPEAT=""
        stty "$TTY_STATE"
        trap - 0 HUP INT TERM
        printf '\n'
        [ "${#PASSWORD}" -ge 8 ] || die "password must be at least 8 characters"
        [ "$PASSWORD" = "$REPEAT" ] || die "passwords do not match"
    else
        PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
        GENERATED_PASSWORD="$PASSWORD"
    fi
    (
        umask 077
        LOGIN_TMP=$(mktemp "$ETC/.dashboard-login.XXXXXX") || exit 1
        trap 'rm -f "$LOGIN_TMP"' 0
        trap 'exit 1' HUP INT TERM
        printf '%s' "$PASSWORD" | python3 -c '
import hashlib, json, secrets, sys
password = sys.stdin.read()
salt = secrets.token_bytes(32)
digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
print(json.dumps(dict(salt=salt.hex(), digest=digest.hex())))' > "$LOGIN_TMP" &&
            mv -f "$LOGIN_TMP" "$ETC/dashboard-login.json"
    ) || die "could not write $ETC/dashboard-login.json"
    say "  wrote $ETC/dashboard-login.json"
    if [ -n "$GENERATED_PASSWORD" ]; then
        say "  password:  $GENERATED_PASSWORD  (shown once — store it)"
    fi
fi

# --- DNS filter suite (optional)              --------------------------------
package_installed() {
    [ "$(dpkg-query -W -f='${db:Status-Status}' "$1" 2>/dev/null)" = "installed" ]
}

offer_addon() {
    addon_default=n
    addon_prompt='[y/N]'
    if [ -f "$UNITDIR/$1" ]; then
        addon_default=y
        addon_prompt='[Y/n]'
    fi
    if [ -t 0 ]; then
        printf '%s %s: ' "$2" "$addon_prompt"
        read -r addon_answer || addon_answer=""
        case "$addon_answer" in
            y|Y|yes|Yes|YES) return 0 ;;
            *) [ -z "$addon_answer" ] || return 1 ;;
        esac
    fi
    [ "$addon_default" = "y" ]
}

DNS_INSTALL=n
if offer_addon deco-dnsmasq.service 'Install or refresh the DNS filter suite (ad-blocking + encrypted upstream)?'; then
    DNS_INSTALL=y
fi
if [ "$DNS_INSTALL" = "n" ]; then
    say "  DNS suite skipped — the Extras panel explains how to add it later"
elif [ "$BIND_ADDR" = "127.0.0.1" ]; then
    say "  DNS suite skipped — no LAN address to bind the resolver to"
else
    # The suite runs the distro dnsmasq + stubby binaries; a fresh box
    # has neither. Install them (announced; apt only) and keep the
    # distro's own dnsmasq/stubby services off the ports we need — but
    # only for packages WE installed, so a pre-existing dnsmasq setup
    # is never touched.
    DNSMASQ_INSTALLED=0
    STUBBY_INSTALLED=0
    package_installed dnsmasq && DNSMASQ_INSTALLED=1
    package_installed stubby && STUBBY_INSTALLED=1
    if [ "$DNSMASQ_INSTALLED" = "0" ] || [ "$STUBBY_INSTALLED" = "0" ]; then
        if [ -t 0 ]; then
            printf 'The DNS suite needs the dnsmasq + stubby packages (not installed) — install them with apt? [Y/n]: '
            read -r PKG_ANSWER || PKG_ANSWER=""
            case "$PKG_ANSWER" in
                n|N|no|No|NO)
                    say "  DNS suite skipped — install dnsmasq + stubby, then re-run"
                    DNS_INSTALL="n"
                    ;;
            esac
        else
            say "  installing the dnsmasq + stubby packages with apt…"
        fi
    fi
    if [ "$DNS_INSTALL" = "y" ] && \
       { [ "$DNSMASQ_INSTALLED" = "0" ] || [ "$STUBBY_INSTALLED" = "0" ]; }; then
        if command -v apt-get >/dev/null 2>&1; then
            apt-get update -qq >/dev/null 2>&1 || true
            if ! DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
                    --no-install-recommends dnsmasq stubby >/dev/null 2>&1; then
                say "  could not install dnsmasq/stubby — DNS suite skipped"
                say "  (install them manually, then re-run install.sh)"
                DNS_INSTALL="n"
            fi
            # apt can auto-start distro units even if it fails later.
            if [ "$DNSMASQ_INSTALLED" = "0" ] && package_installed dnsmasq; then
                systemctl disable --now dnsmasq.service >/dev/null 2>&1 || true
            fi
            if [ "$STUBBY_INSTALLED" = "0" ] && package_installed stubby; then
                systemctl disable --now stubby.service >/dev/null 2>&1 || true
            fi
        else
            say "  dnsmasq/stubby missing and no apt-get — DNS suite skipped"
            DNS_INSTALL="n"
        fi
    fi
    if [ "$DNS_INSTALL" = "n" ]; then
        : # already reported above
    else
        install -d -m 0755 /etc/deco-dns
        install -d -m 0755 /etc/deco-dns/lists /etc/deco-dns/lists-disabled
        [ -f /etc/deco-dns/lists.json ] || printf '[]\n' > /etc/deco-dns/lists.json
        chmod 0644 /etc/deco-dns/lists.json
        if [ ! -f /etc/deco-dns/upstream.json ]; then
            cat > /etc/deco-dns/upstream.json <<EOF
{
 "mode": "dot",
 "servers": [
  {"address": "9.9.9.9", "tls_auth_name": "dns.quad9.net", "tls_port": 853},
  {"address": "149.112.112.112", "tls_auth_name": "dns.quad9.net", "tls_port": 853}
 ]
}
EOF
            chmod 0644 /etc/deco-dns/upstream.json
        fi
        if [ ! -f /etc/deco-dns/blocklist.conf ]; then
            cat > /etc/deco-dns/blocklist.conf <<'BLOCKLIST'
# DecoDash DNS suite - starter blocklist (ad/tracker domains).
# Manage it from Extras > DNS Filter, or edit this file and restart
# deco-dnsmasq.
address=/doubleclick.net/#
address=/googlesyndication.com/#
address=/googleadservices.com/#
address=/google-analytics.com/#
address=/adnxs.com/#
address=/rubiconproject.com/#
address=/pubmatic.com/#
address=/openx.net/#
address=/casalemedia.com/#
address=/criteo.com/#
address=/taboola.com/#
address=/outbrain.com/#
address=/adsrvr.org/#
address=/bluekai.com/#
address=/demdex.net/#
address=/scorecardresearch.com/#
address=/quantserve.com/#
address=/amazon-adsystem.com/#
address=/doubleverify.com/#
address=/adsafeprotected.com/#
BLOCKLIST
            chmod 0644 /etc/deco-dns/blocklist.conf
        fi
        if [ ! -f /etc/deco-dns/dnsmasq.options ]; then
            cat > /etc/deco-dns/dnsmasq.options <<EOF
# DecoDash DNS suite - dnsmasq options (generated at install time).
# Edit and restart with: systemctl restart deco-dnsmasq
port=53
bind-interfaces
listen-address=$BIND_ADDR
no-resolv
server=127.0.0.1#5300
conf-file=/etc/deco-dns/blocklist.conf
conf-dir=/etc/deco-dns/lists
log-queries
log-facility=/var/log/deco-dnsmasq.log
pid-file=/run/deco-dnsmasq.pid
EOF
            chmod 0644 /etc/deco-dns/dnsmasq.options
        fi
        if [ ! -f /etc/deco-dns/stubby.yml ]; then
            cat > /etc/deco-dns/stubby.yml <<'EOF'
# DecoDash DNS suite - encrypted upstream (DoT) to Quad9 (no-logging).
# The address@port syntax is the stubby 0.3.x form (Debian 12/13 ship 0.3.0).
resolution_type: GETDNS_RESOLUTION_STUB
dns_transport_list:
  - GETDNS_TRANSPORT_TLS
tls_authentication: GETDNS_AUTHENTICATION_REQUIRED
tls_query_padding_blocksize: 128
edns_client_subnet_private : 1
round_robin_upstreams: 1
idle_timeout: 10000
listen_addresses:
  - 127.0.0.1@5300
upstream_recursive_servers:
  - address_data: 9.9.9.9
    tls_auth_name: "dns.quad9.net"
    tls_port: 853
  - address_data: 149.112.112.112
    tls_auth_name: "dns.quad9.net"
    tls_port: 853
EOF
            chmod 0644 /etc/deco-dns/stubby.yml
        fi
        install -m 0644 "$SRC/deploy/systemd/deco-dnsmasq.service" "$SRC/deploy/systemd/deco-stubby.service" "$UNITDIR/"
        systemctl daemon-reload
        systemctl enable --now deco-stubby.service >/dev/null 2>&1 || true
        systemctl enable --now deco-dnsmasq.service >/dev/null 2>&1 || true
        sleep 2
        if [ "$(systemctl is-active deco-dnsmasq.service 2>/dev/null)" = "active" ] && \
           [ "$(systemctl is-active deco-stubby.service 2>/dev/null)" = "active" ]; then
            say "  DNS suite: active (dnsmasq on $BIND_ADDR:53, stubby upstream :5300)"
        else
            say "  DNS suite: deco-stubby $(systemctl is-active deco-stubby.service 2>/dev/null), deco-dnsmasq $(systemctl is-active deco-dnsmasq.service 2>/dev/null)"
            say "  note: not both active — journalctl -u deco-dnsmasq -u deco-stubby (port 53 taken? edit /etc/deco-dns/dnsmasq.options)"
        fi
        say "  note: managing it from the console needs the control service (README 'Controls')"
    fi
fi

# --- log collector (optional) ------------------------------------------------
if offer_addon deco-log-collector.service 'Install or refresh the log collector (receive syslog from the Deco nodes)?'; then
    install -m 0644 "$SRC/src/deco_log_collector.py" "$UILIB/"
    install -m 0644 "$SRC/deploy/systemd/deco-log-collector.service" "$UNITDIR/"
    systemctl daemon-reload
    systemctl enable deco-log-collector.service >/dev/null 2>&1 || true
    systemctl restart deco-log-collector.service ||
        say "  note: log collector restart failed — journalctl -u deco-log-collector.service"
    say "  log collector: $(systemctl is-active deco-log-collector.service) (UDP 514 -> /var/lib/deco-log)"
    say "  note: if another syslog server holds port 514, edit DECO_LOG_PORT in the unit and restart it"
else
    say "  log collector skipped — the Log panel explains how to add it later"
fi

# --- activate ------------------------------------------------------------------
systemd-analyze verify "$UNITDIR/deco-monitor.service" "$UNITDIR/deco-monitor.timer" \
    "$UNITDIR/deco-monitor-ui.service" 2>&1 | grep -v '^$' || true
systemctl daemon-reload
# Never die here: a failing first collector run (or a busy port) must
# not leave the install half-done — report and let the timer retry.
systemctl start deco-monitor.service || \
    say "  note: the first collector run did not succeed — the timer retries; journalctl -u deco-monitor.service"
systemctl enable --now deco-monitor.timer >/dev/null 2>&1 || true
systemctl enable deco-monitor-ui.service >/dev/null 2>&1 || true
systemctl restart deco-monitor-ui.service ||
    say "  note: dashboard restart failed — journalctl -u deco-monitor-ui.service"

sleep 2
COLLECTOR_RESULT=$(systemctl show -p Result --value deco-monitor.service 2>/dev/null || printf unknown)
if [ "$COLLECTOR_RESULT" = "success" ]; then
    COLLECTOR="ok — first check done"
else
    COLLECTOR="$COLLECTOR_RESULT — check: journalctl -u deco-monitor.service"
fi
UI=$(systemctl is-active deco-monitor-ui.service 2>&1 || true)

say ""
say "DecoDash installed."
say "  collector: $COLLECTOR (timer: every 30 s)"
say "  dashboard: $UI"
if [ "$BIND_ADDR" = "127.0.0.1" ]; then
    say "  open:      http://127.0.0.1:$PORT (localhost only — see dashboard.env)"
else
    say "  open:      http://$BIND_ADDR:$PORT from the LAN"
fi
say ""
say "Next steps:"
say "  - more nodes: edit $ETC/nodes.json, then: systemctl start deco-monitor.service"
say "  - mesh layout (optional): copy examples/mesh.json to $ETC/mesh.json"
say "  - controls (radio, LEDs, WireGuard/OpenVPN servers, firewall, ...): README 'Controls'"
if systemctl is-active --quiet deco-dnsmasq.service &&
   systemctl is-active --quiet deco-stubby.service; then
    say "  - DNS filter (Extras > DNS Filter): point your router's or Deco's DNS at $BIND_ADDR (guide in the panel)"
fi
say "  - setup + trust model: docs/setup.md and docs/trust-model.md"
say "  - logs: journalctl -u deco-monitor.service -u deco-monitor-ui.service"