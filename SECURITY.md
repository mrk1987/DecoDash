# Security policy

## Scope and intended use

DecoDash is for monitoring and managing **mesh hardware you own**, on a network
you control. The privileged collector and the control service open a **root
channel** on the Deco over the device's `tmpsvr` debug path (TCP 20001). Use it
only on your own devices.

Out of scope, and not supported here:

- Accessing devices or networks you do not own.
- Exposing TCP 20001 or the debug tunnel to the internet.
- Running the collector or control service as a hosted service for others.
- Bypassing another person's account or device binding.

## Operational risks

- **TCP 20001** gives root file read/write to a caller who knows the TP-Link ID
  account password. Keep it on the management LAN and use a unique password.
- **The root key** installed by `collector/deco_root_all.py` is passwordless
  root on the device. Protect the private key. Never commit, upload or share it.
  It lives on the collector host under `/etc/deco-privileged/` and is read only
  by root and the collector.
- **The control service** runs as UID 0 and applies guarded Wi-Fi changes
  (channel, width, radio and client steering). A mistake can disrupt the mesh.
  Keep the stock password path and the saved `authorized_keys` backup so you can
  recover.
- **The dashboard** binds to a LAN address, requires a password (PBKDF2-HMAC-
  SHA256, 600k iterations, salted), and restricts access to a configured
  subnet. Do not expose it to the internet; put it behind a VPN or an SSH
  tunnel if you need remote access.

## What never belongs in this repository

Private keys, TP-Link ID credentials, `known_hosts.json`, `deco.env`, dashboard
credentials, firmware archives, raw device surveys, serial numbers, MAC
addresses or SSIDs of real networks. The `.gitignore` excludes the runtime and
secret files; the committed examples use documentation-range placeholders only.

## Reporting

If you find a vulnerability **in DecoDash**, send it to the maintainer
through [GitHub private vulnerability reporting](https://github.com/mrk1987/DecoDash/security/advisories/new).

For a vulnerability **in the TP-Link Deco firmware itself**, use TP-Link's
security contact and follow coordinated disclosure. See
[`deco-filepush-disclosure`](https://github.com/CPlusPlus17/deco-filepush-disclosure)
for the prior disclosure of the root channel this project builds on.

## Tested hardware

- Deco XE75 (EU) v1.0, firmware `1.4.3` and `1.5.1`.
- Other models, hardware revisions and firmware builds are untested. The root
  channel and the `wl`/`uci` driver details may differ.
