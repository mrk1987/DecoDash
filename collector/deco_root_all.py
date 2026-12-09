"""Root rollout for TP-Link Deco units over the tmpsvr debug channel.

Default is read-only --check. --apply installs the public key in
/etc/dropbear/authorized_keys (vendor key preserved), after proving root
read/write/exec and saving a backup. --rollback restores that backup.

Credentials come from DECO_EMAIL / DECO_PASSWORD, the ignored
work/keys/deco.env, or an interactive prompt. The username is SHA1(exact
TP-Link owner email); the password is the TP-Link ID account password. Once
the key is installed, no password is needed.

Examples:
  python tools/deco_root_all.py --hosts 192.168.68.1 --check --tofu
  python tools/deco_root_all.py --hosts 192.168.68.1 --apply --yes --tofu
  python tools/deco_root_all.py --scan 192.168.68.0/24
  python tools/deco_root_all.py --rollback 192.168.68.1 --yes
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import paramiko

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deco_filepush as fp
import deco_root as root

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_KEY = os.environ.get("DECO_KEY") or os.path.normpath(
    os.path.join(HERE, "..", "work", "keys", "deco_root_key"))
DEFAULT_KNOWN = os.environ.get("DECO_KNOWN") or os.path.normpath(
    os.path.join(HERE, "..", "work", "known_hosts_deco.json"))
DEFAULT_BACKUP = os.environ.get("DECO_BACKUP") or os.path.normpath(
    os.path.join(HERE, "..", "work", "backups", "deco"))
DEFAULT_ENV = os.environ.get("DECO_ENV") or os.path.normpath(
    os.path.join(HERE, "..", "work", "keys", "deco.env"))
AUTH_KEYS = "/etc/dropbear/authorized_keys"
PORT = 20001
FORWARD = ("127.0.0.1", 20002)


def load_env_file(path):
    """Read KEY=VALUE lines without overriding the real environment."""
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    name, value = line.split("=", 1)
                    os.environ.setdefault(name.strip(), value.strip())
    except FileNotFoundError:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def save_json(path, data):
    text = json.dumps(data, indent=2, sort_keys=True)
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return
    except FileNotFoundError:
        pass
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def key_fingerprint(key):
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def public_key_line(key_path):
    pub = key_path + ".pub"
    if os.path.exists(pub):
        return open(pub, encoding="utf-8").read().strip()
    out = subprocess.run(["ssh-keygen", "-y", "-f", key_path],
                         check=True, capture_output=True, text=True).stdout
    return out.strip()


def safe_name(host):
    return host.replace(":", "_").replace("/", "_")


def connect_password(host, email, password, known, tofu, insecure, timeout):
    sock = socket.create_connection((host, PORT), timeout=timeout)
    transport = paramiko.Transport(sock)
    transport.start_client(timeout=timeout)
    try:
        key = transport.get_remote_server_key()
        key_type = key.get_name()
        key_b64 = base64.b64encode(key.asbytes()).decode()
        pinned = known.get(host, {}).get(key_type)
        if pinned and not hmac.compare_digest(pinned, key_b64):
            raise RuntimeError("host key mismatch for %s %s" % (host, key_type))
        if not pinned:
            if not (tofu or insecure):
                raise RuntimeError("unknown host key %s (%s); use --tofu after verifying %s"
                                   % (host, key_type, key_fingerprint(key)))
            known.setdefault(host, {})[key_type] = key_b64
        transport.auth_timeout = max(10, timeout)
        username = hashlib.sha1(email.encode()).hexdigest()
        transport.auth_password(username, password, fallback=False)
        channel = transport.open_channel("direct-tcpip", FORWARD, ("127.0.0.1", 0),
                                         timeout=timeout)
        session = fp.Session(channel)
        session.associate()
        session.host = host
        return transport, channel, session, {"type": key_type, "key": key_b64,
                                             "fingerprint": key_fingerprint(key)}
    except Exception:
        transport.close()
        raise


def connect_password_repin(host, args, known):
    """Password connect that accepts a changed host key when --repin is set.

    A Deco reboot regenerates /etc/dropbear, so both the installed key and the
    host key can be gone. Re-pinning is reported and the new key is stored.
    """
    try:
        return connect_password(host, args.email, args.password, known,
                                args.tofu, args.insecure, args.timeout)
    except RuntimeError as exc:
        if not (getattr(args, "repin", False) and "host key mismatch" in str(exc)):
            raise
        print("%s: host key changed; re-pinning" % host)
        known.pop(host, None)
        return connect_password(host, args.email, args.password, known,
                                True, args.insecure, args.timeout)


def try_key(host, key_path, timeout=20):
    """Return (ok, firmware_text, error) using the installed key + ssh -W."""
    try:
        proc, channel, session = root.open_channel(host, key_path)
        try:
            firmware = root.read_file(session, "/etc/openwrt_release")
        finally:
            channel.close()
        return True, firmware, None
    except Exception as exc:
        return False, None, exc


def fw_label(text):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    for prefix in ("DISTRIB_DESCRIPTION=", "DISTRIB_RELEASE="):
        for line in lines:
            if line.startswith(prefix):
                return line.split("=", 1)[1].strip("'\"")
    return lines[-1] if lines else ""


def read_optional(session, path):
    try:
        return root.read_file(session, path)
    except Exception:
        return None


def check_host(host, args, known):
    row = {"host": host, "mode": "check", "root_read": False, "root_exec": None,
           "key_present": None, "key_auth": False, "action": "none", "error": None}
    pub = public_key_line(args.key)
    ok, firmware, err = try_key(host, args.key, timeout=args.timeout)
    if ok:
        row.update(key_auth=True, root_read=True, key_present=True, action="already-rooted")
        row["firmware"] = fw_label(firmware)
        return row
    row["key_error"] = str(err) if err else None
    if not (args.email and args.password):
        row["error"] = "key auth failed and DECO_EMAIL/DECO_PASSWORD not set"
        return row
    try:
        transport, channel, session, hk = connect_password(
            host, args.email, args.password, known, args.tofu, args.insecure, args.timeout)
    except Exception as exc:
        row["error"] = "password auth failed: %s" % type(exc).__name__
        return row
    try:
        row["hostkey"] = hk
        firmware = read_optional(session, "/etc/openwrt_release")
        shadow = read_optional(session, "/etc/shadow")
        row["root_read"] = bool(firmware and shadow and "root:" in shadow)
        row["firmware"] = fw_label(firmware)
        existing = read_optional(session, AUTH_KEYS) or ""
        row["key_present"] = pub.split()[1] in existing
        row["action"] = "key-already-present" if row["key_present"] else "needs-key"
    finally:
        channel.close()
    return row


def apply_host(host, args, known):
    row = {"host": host, "mode": "apply", "root_read": False, "root_exec": False,
           "key_present": None, "key_installed": False, "key_auth": False,
           "action": "none", "error": None}
    pub = public_key_line(args.key)
    pub_b64 = pub.split()[1]
    if not pub.startswith("ssh-rsa "):
        row["error"] = "public key is not ssh-rsa; Dropbear accepts only ssh-rsa here"
        return row

    ok, firmware, err = try_key(host, args.key, timeout=args.timeout)
    if ok:
        row.update(key_auth=True, root_read=True, key_present=True, action="already-rooted")
        row["firmware"] = fw_label(firmware)
        if getattr(args, "ensure", False):
            row["root_exec"] = None  # --ensure skips the command channel
            return row
        proc, channel, session = root.open_channel(host, args.key)
    else:
        if not (args.email and args.password):
            row["error"] = "key auth failed and DECO_EMAIL/DECO_PASSWORD not set"
            return row
        try:
            transport, channel, session, hk = connect_password_repin(host, args, known)
            row["hostkey"] = hk
        except Exception as exc:
            row["error"] = "password auth failed: %s" % type(exc).__name__
            return row

    try:
        firmware = read_optional(session, "/etc/openwrt_release") or ""
        shadow = read_optional(session, "/etc/shadow") or ""
        row["root_read"] = bool(firmware and shadow and "root:" in shadow)
        row["firmware"] = fw_label(firmware)
        existing = read_optional(session, AUTH_KEYS) or ""
        row["key_present"] = pub_b64 in existing

        if row["key_present"]:
            row["action"] = "key-already-present"
        else:
            os.makedirs(args.backup_dir, exist_ok=True)
            stem = os.path.join(args.backup_dir, safe_name(host))
            with open(stem + ".authorized_keys", "w", encoding="utf-8", newline="") as fh:
                fh.write(existing)
            save_json(stem + ".json", {
                "host": host, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "firmware": row["firmware"], "hostkey": row.get("hostkey"),
                "public_key": pub, "original_bytes": len(existing),
            })
            content = (existing.rstrip("\n") + "\n" if existing.strip() else "") + pub + "\n"
            root.write_file(session, AUTH_KEYS, content)
            back = root.read_file(session, AUTH_KEYS)
            if pub_b64 not in back:
                raise RuntimeError("readback does not contain the installed key")
            if existing.strip() and not back.startswith(existing.rstrip("\n")):
                raise RuntimeError("readback lost the original authorized_keys content")
            row["key_installed"] = True
            row["key_present"] = True
            row["action"] = "key-installed"

        try:
            exec_out = root.run(session, "id; uname -a; "
                                          "getfirm MODEL 2>/dev/null; "
                                          "getfirm SOFTVERSION 2>/dev/null; "
                                          "getfirm HARDVERSION 2>/dev/null")
            row["root_exec"] = "uid=0" in exec_out
            row["exec_sample"] = exec_out.strip().splitlines()[:3]
        except Exception as exc:
            row["root_exec"] = False
            row["exec_error"] = str(exc)
    finally:
        channel.close()

    if not row["key_auth"]:
        ok, _fw, err = try_key(host, args.key, timeout=args.timeout)
        row["key_auth"] = ok
        if not ok:
            row["error"] = "key auth verification failed: %s" % err
    return row


def rollback_host(host, args, known):
    if not (args.email and args.password):
        raise SystemExit("rollback needs DECO_EMAIL/DECO_PASSWORD")
    stem = os.path.join(args.backup_dir, safe_name(host))
    backup = stem + ".authorized_keys"
    if not os.path.exists(backup):
        raise SystemExit("no backup for %s at %s" % (host, backup))
    original = open(backup, encoding="utf-8", newline="").read()
    transport, channel, session, _hk = connect_password_repin(host, args, known)
    try:
        root.write_file(session, AUTH_KEYS, original)
        back = root.read_file(session, AUTH_KEYS)
        if back != original:
            raise RuntimeError("rollback readback differs from backup")
        print("rolled back %s (%d bytes)" % (host, len(original)))
    finally:
        channel.close()


def scan(cidr, timeout):
    net = ipaddress.ip_network(cidr, strict=False)

    def probe(ip):
        try:
            sock = socket.create_connection((str(ip), PORT), timeout=timeout)
            sock.close()
            return str(ip)
        except OSError:
            return None

    with ThreadPoolExecutor(max_workers=64) as pool:
        found = [h for h in pool.map(probe, net.hosts()) if h]
    return sorted(found, key=lambda x: tuple(int(p) for p in x.split(".")))


def print_rows(rows):
    for r in rows:
        if r.get("error"):
            print("%-15s ERROR  %s" % (r["host"], r["error"]))
            continue
        print("%-15s %-28s read=%s exec=%s key=%s key_auth=%s  %s" % (
            r["host"], (r.get("firmware") or "")[:28],
            "yes" if r.get("root_read") else "no",
            "-" if r.get("root_exec") is None else ("yes" if r["root_exec"] else "no"),
            "yes" if r.get("key_present") else "no",
            "yes" if r.get("key_auth") else "no",
            r.get("action", "")))


def prompt_credentials(args):
    """Ask on a terminal when neither the environment nor the flags hold an ID."""
    if args.email and args.password:
        return
    try:
        if not args.email:
            args.email = input("TP-Link ID email: ").strip() or None
        if not args.password:
            args.password = getpass.getpass("TP-Link ID password: ") or None
    except (EOFError, KeyboardInterrupt):
        pass


def main():
    load_env_file(DEFAULT_ENV)
    ap = argparse.ArgumentParser()
    ap.add_argument("--hosts", help="comma-separated IPs")
    ap.add_argument("--scan", help="CIDR to scan for TCP 20001")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ensure", action="store_true",
                    help="install the key only where it is missing")
    ap.add_argument("--nodes", help="DecoDash nodes.json to take addresses from")
    ap.add_argument("--repin", action="store_true",
                    help="accept a changed Deco host key after a reboot")
    ap.add_argument("--rollback", metavar="HOST")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--tofu", action="store_true")
    ap.add_argument("--insecure", action="store_true")
    ap.add_argument("--email", default=os.environ.get("DECO_EMAIL"))
    ap.add_argument("--password", default=os.environ.get("DECO_PASSWORD"))
    ap.add_argument("--key", default=os.environ.get("DECO_KEY", DEFAULT_KEY))
    ap.add_argument("--known", default=DEFAULT_KNOWN)
    ap.add_argument("--backup-dir", default=DEFAULT_BACKUP)
    ap.add_argument("--json", help="write the report here")
    ap.add_argument("--timeout", type=float, default=8)
    args = ap.parse_args()

    if not os.path.exists(args.key):
        raise SystemExit("key not found: %s" % args.key)
    known = load_json(args.known, {})

    if args.scan:
        found = scan(args.scan, max(0.3, min(args.timeout, 2.0)))
        print("TCP 20001 open on: %s" % (", ".join(found) if found else "(none)"))
        if not found:
            return
        if not (args.check or args.apply):
            return
        args.hosts = ",".join(found)

    prompt_credentials(args)

    if args.nodes and not args.hosts:
        try:
            with open(args.nodes, encoding="utf-8") as fh:
                contents = json.load(fh)
        except OSError as exc:
            raise SystemExit("cannot read --nodes: %s" % exc)
        entries = contents.get("nodes") if isinstance(contents, dict) else contents
        if not isinstance(entries, list):
            raise SystemExit("--nodes must contain a node list")
        args.hosts = ",".join(str(entry["address"]) for entry in entries
                              if isinstance(entry, dict) and entry.get("address"))
        if not args.hosts:
            raise SystemExit("--nodes has no addresses")

    if args.rollback:
        if not args.yes:
            raise SystemExit("rollback changes the device; re-run with --yes")
        rollback_host(args.rollback, args, known)
        save_json(args.known, known)
        return

    if not args.hosts:
        raise SystemExit("give --hosts, --scan or --rollback")

    if args.apply or args.ensure:
        if not args.yes:
            raise SystemExit("--apply installs a root key; re-run with --yes")
        mode = "apply"
    else:
        mode = "check"

    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    rows = []
    for host in hosts:
        print("== %s (%s)" % (host, mode))
        try:
            row = (apply_host if mode == "apply" else check_host)(host, args, known)
        except Exception as exc:
            row = {"host": host, "mode": mode, "error": "%s: %s" % (type(exc).__name__, exc)}
        rows.append(row)
        print_rows([row])
        save_json(args.known, known)
        if args.json:
            save_json(args.json, rows)

    if args.json:
        save_json(args.json, rows)
    print("\n%d host(s) processed" % len(rows))
    if any(r.get("error") for r in rows):
        return 1


if __name__ == "__main__":
    sys.exit(main())
