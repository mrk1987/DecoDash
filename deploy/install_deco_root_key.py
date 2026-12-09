#!/usr/bin/env python3
"""Install the Deco root-key self-heal unit on the collector host (an LXC/VM).

This example installer targets a Proxmox LXC container reached over SSH to the
PVE host, which is how the reference deployment runs. Point it at your own host
with environment variables:

    DECO_PVE_HOST=<pve-host-ip> DECO_CTID=<container-id> \
        python deploy/install_deco_root_key.py

If you run the collector somewhere else (a plain VM, a Raspberry Pi), copy the
collector/deco_root_all.py and the two unit files into place yourself and
enable deco-root-key.timer; this script is only a convenience for the LXC case.

It pushes the current collector/deco_root_all.py and the two unit files into
the container, creates the backup directory, reloads systemd, enables the timer
and runs one check. It never copies credentials: /etc/deco-privileged must
already contain deco_root_key, known_hosts.json and deco.env from the collector
deployment.

Safe to re-run: files are replaced, the timer is re-enabled and one check runs.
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
FILES = {
    os.path.join(ROOT, "collector", "deco_root_all.py"):
        "/usr/local/lib/deco-privileged/tools/deco_root_all.py",
    os.path.join(ROOT, "deploy", "systemd", "deco-root-key.service"):
        "/etc/systemd/system/deco-root-key.service",
    os.path.join(ROOT, "deploy", "systemd", "deco-root-key.timer"):
        "/etc/systemd/system/deco-root-key.timer",
}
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
    rc, text, errors = run(
        ssh, "pct exec %s -- %s" % (CTID, command), timeout=timeout)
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
    remote_tmp = "/tmp/_deco_key_install_%d_%s" % (
        os.getpid(), os.path.basename(local_path))
    sftp = ssh.open_sftp()
    try:
        sftp.put(local_path, remote_tmp)
    finally:
        sftp.close()
    rc, text, errors = run(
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
        container(ssh, "install -d -m 0700 /var/lib/deco-privileged/backups")
        container(ssh, "systemctl daemon-reload")
        container(ssh, "systemctl enable --now deco-root-key.timer")
        print("-- one check --")
        container(ssh, "systemctl start deco-root-key.service", timeout=240)
        container(ssh, "systemctl show -p Result -p ExecMainStatus deco-root-key.service",
                  check=False)
        container(ssh, "systemctl list-timers deco-root-key.timer --no-pager",
                  check=False)
        print("\nDone. The key check runs every five minutes; a Deco reboot is "
              "repaired on the next run.")
    finally:
        ssh.close()


if __name__ == "__main__":
    main()
