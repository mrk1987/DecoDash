# Credits

DecoDash stands on earlier work by others. The live-telemetry and control
features depend on a root channel on the Deco XE75 that this project did not
discover — it only builds a dashboard on top of it.

## The root route

The privileged collector reaches each Deco over an SSH/root channel that is
opened through the device's **`tmpsvr` debug path on TCP port 20001**. The
discovery and public disclosure of that file-write-to-root path is the work of:

- **CPlusPlus17** — [`deco-filepush-disclosure`](https://github.com/CPlusPlus17/deco-filepush-disclosure),
  the 2026 disclosure and proof-of-concept for the `tmpsvr` root file-write
  path. DecoDash's rooting relies on this route; the PoC itself is **not**
  vendored here. All credit for finding it belongs to that project.
- **CPlusPlus17** — [`deco-iot-vlan`](https://github.com/CPlusPlus17/deco-iot-vlan),
  further community runtime work on the XE75 that informed this project.

## Prior academic and conference research

- **"Untangling the Knot: Breaking Access Control in Home Wireless Mesh
  Networks"**, CCS 2024 — prior work on the `:20001 → tmpsvr` debug channel.
- **"Fallen Tower of Babel"**, Black Hat USA 2024 — related analysis of the
  same debug channel.

## Other references

- [amosyuen/ha-tplink-deco](https://github.com/amosyuen/ha-tplink-deco) — a
  local Home Assistant integration for Deco and its documented limitations.

If you believe your work should be credited here and is not, please open an
issue.
