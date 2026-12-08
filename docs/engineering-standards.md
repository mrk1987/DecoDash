# DecoDash engineering and release standards

**Proposed spec · 8 December 2026**

DecoDash monitors a TP-Link Deco mesh and can optionally administer it. Treat monitoring, device control, and DNS as separate operational capabilities. A fresh install should give users a useful read-only dashboard. Enable device writes and DNS changes explicitly.

## 1. Starting point

- **Public GitHub.** [mrk1987/DecoDash](https://github.com/mrk1987/DecoDash) is public. `main` is unprotected; there are no branch rules, registered workflows or published releases. The tree has a README, MIT license text, credits, security policy, example configs, Python tests, collector tooling, systemd units, and a vanilla JS/CSS/HTML UI. GitHub classifies the license as Other. Review its detection against the actual text and third-party notices before changing anything.
- **Support matrix.** Keep one published Python floor (3.11+) consistent across the README, installer and docs, and test it against the actual release.
- **Deployment evidence.** A Debian container rehearsal has recorded issues with shell line endings, missing units, and DNS dependencies. Physical Raspberry Pi and Docker support are release targets in this spec. Label results by board, OS, architecture, and tested features.

## 2. GitHub and public export

| Area | Proposed standard |
| --- | --- |
| Public boundary | Branch from public `main`. Copy only reviewed changes from the development checkout. Review the staged diff and the full set of outgoing changes before pushing. Review the staged diff, full set of outgoing commits, and generated artifacts before pushing. |
| Private data | Use synthetic mesh fixtures and demo images. Exclude real SSIDs, MAC/BSSIDs, device and client labels, internal addresses, router configs, VPN material, floor plans, SSH keys, backups, and raw logs. Check screenshots and archived assets as well as text. Use documentation IP ranges such as `192.0.2.0/24`. |
| Default branch | Add a ruleset for `main`. Block deletion and force pushes. Require PRs and the stable CI check once the workflow has run successfully. For solo maintenance, allow the owner to merge a passing PR without an impossible independent approval. Keep routine owner writes on feature branches. |
| Contribution | Keep README setup, supported devices, trust boundaries, and support status current. Add a concise contributing guide and bug template asking for version, install mode, redacted symptoms, and expected behavior. Route sensitive reports through the private channel in `SECURITY.md`. |
| Dependency and secret checks | Enable Dependabot alerts and configure grouped updates for GitHub Actions and pip dependencies where applicable. Enable GitHub secret scanning and push protection where available. Add an export check for DecoDash-specific private files and fixture data. |
| Reviews | Flag changes touching installer scripts, service privileges, control actions, firewall, DNS, or VPN. Record test evidence, operational side effects, and recovery steps in the PR. Use narrowly scoped commits and keep unrelated changes out. |

References [GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) · [Dependabot](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference)

## 3. CI and releases

- **First required check.** Run on pull requests and pushes to `main` using a GitHub-hosted Linux runner, synthetic config, and mocked transport. Install the declared dependencies and pytest, then run `python -m pytest -q`. Test Python 3.11 and a current stable Python, with the exact versions recorded in CI. Add Ruff linting and formatting checks after baselining the public tree. Keep the required aggregate check independent of path filters.
- **Workflow security.** Grant `contents: read` by default and pin actions to full commit SHAs. Run PR code through `pull_request`. Keep release permissions in a trusted job and keep fork code, credentials, and the home LAN out of privileged workflows. [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use)
- **Targeted gates.** Run `sh -n` and ShellCheck for released POSIX shell scripts. Enforce LF for scripts and units through `.gitattributes`. Verify systemd units in a matching Linux environment. Add browser smoke tests for login, dashboard, topology, and node-panel behavior using synthetic data.
- **Release.** Use version tags and GitHub Releases. Tag the green public commit and build assets from that same revision. Include a changelog, tested platforms, upgrade and rollback steps, and checksums for downloadable packages. Record registry image digests if publishing containers. A change in install behavior or supported hardware deserves release notes. [GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)

## 4. Python and service boundaries

- **Structure.** Follow PEP 8 and keep one lint/format configuration. Keep mesh parsing, planning, transport, storage, and HTTP handling separately testable. Type config models, API inputs, and action results first. Use the standard library for the core where practical and declare any collector dependencies explicitly. Isolate Python dependencies in a virtual environment when using pip on the Pi. [PEP 8](https://peps.python.org/pep-0008/)
- **I/O and state.** Set deadlines for device calls. Use bounded polling and retry only safe reads with backoff. Treat a timed-out write as an unknown outcome and read back state before retrying. Serialize writes per device where needed. Validate sizes and schemas at boundaries. Write state atomically, preserve compatibility with older configs, and bound retention and queue growth.
- **Errors and logs.** Return actionable failures with an operation or request ID. Distinguish stale telemetry, offline nodes, unsupported features, permission errors, and unknown write outcomes. Keep credentials, peer configs, and raw device responses out of logs.
- **Privilege separation.** Give the dashboard a dedicated low-privilege identity. Limit access to control sockets and secrets to the components that need them. Keep the browser API behind authentication, enforce authorization server-side, and protect state-changing session requests against CSRF. Require explicit confirmation for high-impact actions and verify resulting state. Bind the dashboard to a trusted interface or place it behind an authenticated TLS reverse proxy. Keep the control plane off the public internet.
- **Regression coverage.** Cover offline and slow nodes, partial telemetry, malformed config, concurrency, denied writes, and restart recovery. Exercise privilege and service-failure paths with mocks in CI. Save hardware tests for an isolated spare device or lab mesh.

## 5. JavaScript, HTML, and CSS

| Layer | Proposed standard |
| --- | --- |
| JavaScript | Keep vanilla modules and native browser APIs. Reuse the shared node-panel entry point across topology, fleet, and list views. Centralize fetch timeouts, error handling, and cancellation. Discard responses from a previous node selection. Keep control request ordering compatible with the backend and disable repeated submissions while an action is pending. Use `textContent` or DOM APIs for telemetry and user-supplied strings. |
| User feedback | Show loading, empty, stale, offline, partial, and error states. Retain last-known data with its timestamp. Keep status readable without color. Report the actual result of a control action and make an unknown outcome visible. |
| HTML | Use landmarks, logical headings, native buttons and links, labels, and proper table headers. Manage dialog focus and return it when the panel closes. Provide keyboard-accessible ways to select nodes and a list or table alternative to the topology graphic. |
| CSS | Use custom properties for shared colors, spacing, and typography. Keep selectors shallow and component-scoped. Use Grid or Flexbox for responsive layouts, preserve visible focus, respect reduced-motion preferences, and keep tables usable at narrow widths. |
| Browser QA | Target WCAG 2.2 AA. Check keyboard use, contrast, zoom and reflow, and screen-reader labels. Run smoke tests on desktop and mobile layouts. Add an accessibility scanner to catch routine regressions and keep manual checks for focus order and topology interactions. |

References [MDN on native semantics and ARIA](https://developer.mozilla.org/en-US/docs/Web/Accessibility/ARIA/Guides/Techniques) · [WCAG 2.2](https://www.w3.org/TR/WCAG22/)

## 6. Raspberry Pi deployment

| Mode | Best fit | Release requirement |
| --- | --- | --- |
| Native Raspberry Pi OS Lite with systemd | Recommended first for the full stack, including optional control and DNS on the LAN. | Publish a sanitized installer, tested OS and Python requirements, service identities, and upgrade and uninstall instructions. |
| Docker Compose on Raspberry Pi OS | Good fit for portable read-only dashboard deployment. A host collector can feed sanitized telemetry through a read-only mount. | Publish an ARM64 image and Compose example. Document and test any collector or control integration before claiming support for it. |

### Native systemd

1. Start with 64-bit Raspberry Pi OS Lite on a supported board. Qualify the exact OS image and board before listing them as supported. Use wired Ethernet where practical, a reliable power supply, and a DHCP reservation. Use a high-endurance card or SSD if writing continuous history. [Raspberry Pi OS](https://www.raspberrypi.com/documentation/computers/os.html)
2. Install from a versioned release. Check prerequisites, ports and service users before changing files. Keep code, configuration, credentials, and mutable state in separate paths. An idempotent upgrade should preserve local config. Document what uninstall removes and how the operator can explicitly remove data.
3. Use dedicated service users and restrictive permissions. Apply compatible systemd hardening and test it with each unit. Use bounded restarts and journald retention. Verify that a reboot restores the dashboard and collection without intervention.
4. Enable device writes, DNS, and VPN features only when selected. For DNS, verify which service owns TCP and UDP port 53, test resolution from a lab client, and document the previous resolver settings before making it available to the mesh.

### Docker Compose

1. Start with the web UI and a sanitized read-only telemetry mount. Use a small, trusted base image, a non-root user, a read-only root filesystem where practical, and explicit writable mounts for state the container owns. Exclude local configs and secrets from the build context. Limit published ports to the intended interface. [Docker build practices](https://docs.docker.com/build/building/best-practices/) · [Bind mounts](https://docs.docker.com/engine/storage/bind-mounts/)
2. Drop unnecessary capabilities and enable `no-new-privileges`. Avoid privileged mode, the Docker socket, and broad host mounts. Keep DNS and privileged device management native initially. If a control socket is ever mounted, treat access to it as administrative authority and test the host/container identity and permission boundary.
3. Build for `linux/arm64`, and add `linux/amd64` for x86 users if both pass. Test on real Pi hardware as well as in CI. Use a local health check for the app process and report stale mesh data independently. Configure restart and log rotation explicitly. [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/) · [Docker on Raspberry Pi OS](https://docs.docker.com/engine/install/raspberry-pi-os/)
4. Record the deployed image digest. Keep persistent volumes outside the image and test recovery from a stopped or replaced container. If a release migrates state, back up and test whether the older version can reopen it before promising rollback.

## 7. Release acceptance checklist

- [ ] Public export review covers outgoing history, docs, screenshots, example configs, and package/image contents.
- [ ] Required CI passes on the release commit. Dashboard and config examples work with synthetic data and zero home LAN access.
- [ ] Fresh install and repeat install pass on each advertised mode. For the Pi record model, OS, architecture, version, install mode, and memory/disk behavior over a normal polling interval.
- [ ] Browser smoke test covers sign-in where enabled, topology and device panels, stale state, and restart recovery.
- [ ] For any advertised write, DNS, or VPN feature, demonstrate it on isolated hardware with readback or client-side verification. Check failure handling and restoration of prior settings.
- [ ] Upgrade from the previous supported release preserves configuration and history. Restore a backup and verify rollback, including service and image versions. Report isolated hiccups separately from recurring failures.
- [ ] Release notes distinguish automated tests, Debian/container rehearsal, and physical Pi evidence. Record any unsupported feature for each install mode.

**Rollout order** · Review the public export boundary, establish one required CI check, qualify native Pi read-only install and recovery, publish the first tagged release, then qualify Docker read-only. Add optional deployment capabilities as their boundaries and recovery paths are tested.
