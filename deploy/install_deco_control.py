#!/usr/bin/env python3
"""Install the Deco control service on the collector host (an LXC/VM).

Targets a Proxmox LXC over SSH to the PVE host (the reference deployment).
Point it at your own host:

    DECO_PVE_HOST=<pve-host-ip> DECO_CTID=<container-id> \
        python deploy/install_deco_control.py

It pushes the collector toolset (every collector/*.py, so the control
service never misses a module it imports) and the unit file, enables the
service, restarts it so upgrades pick up the new code, and shows its
status. The service owns the root key and listens on
/run/deco-control/control.sock (root:deco-monitor-view, 0660); the web process
only forwards authenticated requests. Run it after the collector deployment:
/etc/deco-privileged must already hold the key, known hosts and deco.env.

Safe to re-run: files are replaced and the service restarted.
"""
import os
import posixpath
import shlex
import sys

try:
    import paramiko
except ImportError:
    sys.exit("paramiko is required: pip install paramiko")

HOST = os.environ.get("DECO_PVE_HOST", "192.0.2.2")  # the Proxmox host, or set the env var
USER = os.environ.get("DECO_PVE_USER", "root")
CTID = os.environ.get("DECO_CTID", "100")            # the collector container id
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = "/usr/local/lib/deco-privileged/tools"
FILES = {
    os.path.join(ROOT, "collector", name): os.path.join(TOOLS_DIR, name)
    for name in sorted(os.listdir(os.path.join(ROOT, "collector")))
    if name.endswith(".py")
}
FILES[os.path.join(ROOT, "deploy", "systemd", "deco-control.service")] = \
    "/etc/systemd/system/deco-control.service"
SECRETS = ("deco_root_key", "known_hosts.json", "deco.env")


def die(message):
    print("ERROR: %s" % message, file=sys.stderr)
    sys.exit(1)


def run(ssh, command, timeout=180):
    _, out, err = ssh.exec_command(command, timeout=timeout)
    text = out.read().decode("utf-8", errors="replace")
    errors = err.read().decode("utf-8", errors="replace")
    return out.channel.recv_exit_status(), text, errors


def container(ssh, command, timeout=180, check=True, label=None):
    rc, text, errors = run(ssh, "pct exec %s -- %s" % (CTID, command), timeout=timeout)
    if text.strip():
        print(text.rstrip())
    if errors.strip():
        print("WARN: %s" % errors.strip(), file=sys.stderr)
    if check and rc != 0:
        die("%s failed (rc=%d)" % (label or command, rc))
    return rc


def push(ssh, local_path, container_path):
    if not os.path.isfile(local_path):
        die("missing local file: %s" % local_path)
    parent = posixpath.dirname(container_path) or "/"
    container(ssh, "mkdir -p %s" % shlex.quote(parent), label="mkdir %s" % parent)
    remote_tmp = "/tmp/_deco_control_%d_%s" % (
        os.getpid(), os.path.basename(local_path))
    sftp = ssh.open_sftp()
    try:
        sftp.put(local_path, remote_tmp)
    finally:
        sftp.close()
    rc, _text, errors = run(
        ssh,
        "pct push %s %s %s; rc=$?; rm -f %s; exit $rc" % (
            CTID, shlex.quote(remote_tmp),
            shlex.quote(container_path), shlex.quote(remote_tmp)),
    )
    if rc != 0:
        die("push to CT%s:%s failed: %s" % (CTID, container_path, errors.strip()))
    print("OK %s -> CT%s:%s" % (local_path, CTID, container_path))


def main():
    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
    try:
        ssh.connect(HOST, username=USER, timeout=10)
    except Exception as exc:
        die("cannot connect to %s: %s" % (HOST, exc))
    try:
        for secret in SECRETS:
            rc, _, _ = run(
                ssh, "pct exec %s -- test -s /etc/deco-privileged/%s" % (CTID, secret))
            if rc != 0:
                die("/etc/deco-privileged/%s is missing; run the collector deployment first"
                    % secret)
        for local_path, container_path in FILES.items():
            push(ssh, local_path, container_path)
        print("-- unit verification --")
        container(ssh, "systemd-analyze verify /etc/systemd/system/deco-control.service",
                  check=False)
        container(ssh, "systemctl daemon-reload")
        container(ssh, "systemctl enable deco-control.service")
        # explicit restart: enable --now leaves an already-running service
        # on the old code after an upgrade
        container(ssh, "systemctl restart deco-control.service")
        print("-- status --")
        container(ssh, "systemctl show -p Result -p ActiveState -p SubState "
                       "deco-control.service", check=False)
        print("-- boot enablement --")
        container(ssh, "systemctl is-enabled deco-control.service", check=False)
        container(ssh, "ls -l /run/deco-control/control.sock", check=False)
        print("-- probe (unknown action, no device contact) --")
        container(ssh, "/usr/bin/python3 -Es "
                       "/usr/local/lib/deco-privileged/tools/deco_control.py --probe")
        print("\nDone. The console now forwards authenticated actions to the "
              "control service.")
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
