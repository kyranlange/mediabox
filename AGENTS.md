# Mediabox - Agent Handbook

Rules an agent would otherwise get wrong. The project overview, prerequisites, and service list are
in `README.md` (with technical internals in `architecture.md`); the stack is defined by
`docker-compose.yml`, `mediabox.py`, `change_vpn.py`, `setup_syncthing_client.py`
(with thin `mediabox.sh`/`change_vpn.sh` shims), `lib/`, `prep/`, and `plex-meta-manager/`.

## Project Instructions

- Keep responses concise. Minimise tokens and cost.
- **Err on the side of clear brevity in everything written down** — comments, `AGENTS.md`,
  `README.md`, commit bodies. State the point once and stop. Do not narrate how a conclusion was
  reached or restate what the script or YAML says. The story behind a change belongs in the commit
  message. **Documentation nobody finishes reading documents nothing.**
- **Docs and comments describe the system as it is in this commit**, never planned or in-progress
  work ("is moving to"). Exception: `implementation-plan.md` is tracked intentionally as the
  maintainer's running implementation plan and backlog.
- **Name who acts and what a phrase refers to.** Write `mediabox.py` overwrites
  `homepage/services.yaml`, not "the file is overwritten"; name the script or service, not "it",
  wherever more than one thing could be meant.
- **Comment Python idiomatically and briefly**: give every module and public function a concise
  PEP 257 docstring, and add short inline `#` comments on non-obvious blocks (and non-obvious
  Compose or YAML settings) noting why, dependencies, assumptions, and side-effects (for example,
  security invariants, file-permission constraints, or why a service needs `cap_add` or
  `network_mode: host`). Never restate obvious syntax, and never reference ephemeral review or
  ticket IDs (such as `f3` or `c1`) — comments must stand alone far into the future.
- **Do not install any executables** (binaries, CLIs, packages, or other runnable tools), and never
  download them to do so. Give the user copy-pasteable installation instructions; prefer running
  tooling inside a container. `mediabox.py` must never install or update Docker Engine or Docker
  Compose. Keep setup scripts stdlib-only Python 3 (Python 3.12+ on Ubuntu 24.04+).
- **Before proposing a new container image, dependency, or tool**, check its licence, maintenance
  status, and usage terms, and survey alternatives.
- **One source of truth, in a standard notation.** Flag any custom format before building on it.
- Be cloud-native: prefer containers and standard Docker Compose patterns over host-level packages
  or custom scripts.
- **Security from the start**, considered before any change is written:
  - Bind published ports to `${IP_ADDRESS}` (not `0.0.0.0`) and treat dashboards (Homepage,
    Portainer, WUD, Kometa Quickstart, Glances, Beszel, Dozzle, ntfy, Uptime Kuma, Backrest, Syncthing) as LAN-only on a trusted network.
  - Run setup scripts as a non-root user (`mediabox.py` and `change_vpn.py` exit when
    `os.geteuid() == 0`) and run containers as the `mediabox` system account (`PUID`/`PGID` or
    `user: "${PUID}:${PGID}"`).
  - Prefer `dockerproxy` (`dockerproxy:2375` on the internal `dockerproxy` network, read-only, with
    no published host port) over mounting `/var/run/docker.sock`. Justify any direct Docker socket
    mount, `cap_add`, `pid: host`, `network_mode: host`, or `security_opt`.
  - Never commit secrets, credentials, API keys, or generated runtime files (`.env`, `*.env`,
    `beszel/.env`, `dozzle/users.yml`, `homepage/.env`, `immich/.env`, `ntfy/.env`, `recyclarr/.env`, `recyclarr/config/secrets.yml`, `wud/.env`, `gluetun/.env`, `gluetun/deluge.env`,
    `gluetun/auth/config.toml`, PIA/Deluge credentials, Homepage widget keys, Kometa tokens).
    Generated secret files (`.env`, `historical/env_files/*.env`, `beszel/.env`, `homepage/.env`,
    `immich/.env`, `ntfy/.env`, `recyclarr/.env`, `wud/.env`, `gluetun/.env`, `gluetun/deluge.env`, `gluetun/auth/config.toml`) must be
    `chmod 600` (`wud` runs as root inside its container, so `./.env:ro` stays readable). `plex-meta-manager/config.yml`, `recyclarr/config/secrets.yml`, and `dozzle/users.yml` are
    created group `mediabox` `chmod 640` (falling back to `0644` with a warning if the operator is
    not in group `mediabox`, except `secrets.yml` and `dozzle/users.yml` which abort instead of widening permissions).
  - Keep torrent and Usenet clients (`deluge`, `sabnzbd`) routed through Gluetun's custom PIA
    WireGuard tunnel (`network_mode: "service:gluetun"`, `VPN_PORT_FORWARDING=on`,
    `VPN_PORT_FORWARDING_PROVIDER=private internet access`). Keep its generated private key in
    `gluetun/.env` (`chmod 600`), and keep the control server bound to `127.0.0.1:8000` with
    read-only routes in `gluetun/auth/config.toml`; `speedtest-vpn` also shares Gluetun's namespace.
- **Keep `AGENTS.md` up to date** with what an agent would get wrong without it. **Do not describe
  how a feature works here.**

### Stack Conventions

- **Adding or removing a service touches five places**: `docker-compose.yml` (keep services in
  alphabetical order, check for host port collisions, bind to `${IP_ADDRESS}`, attach
  `logging: *default-logging`, join `networks: [mediabox]` instead of `network_mode: "bridge"`,
  set `TZ=${TZ}` + `/etc/localtime:/etc/localtime:ro`, use `lscr.io/linuxserver/*:latest` for
  LinuxServer images, and specify explicit image tags), `mediabox.py`
  (create persistent directories and any `chmod 600` env files), `.gitignore` (ignore runtime data
  directories and backups), `prep/services.yaml` (plus any local icon in `prep/icons/`), and
  `README.md`.
- **Edit `prep/*.yaml` for upstream templates; keep widget secrets in `homepage/.env`**:
  `mediabox.py` renders `prep/*.yaml` (`locip` and `thishost` placeholders) and 3-way merges
  changes into `homepage/*.yaml` against `homepage/.base/` via `git merge-file` (on first upgrade
  without a baseline it leaves live files untouched, writes `homepage/*.yaml.new`, and seeds
  `homepage/.base/` for future merges; on conflicts it leaves live files and `.base/` untouched
  and writes `.new`). Keep `"{{HOMEPAGE_VAR_*}}"` placeholders intact in `prep/services.yaml`;
  never commit real keys.
- **Use `docker compose` (v2 plugin)**, never legacy `docker-compose`.
- **Check cross-service side-effects before editing**: `jellyfin` is intentionally commented out
  in `docker-compose.yml`; `gluetun` is excluded from WUD auto-recreate
  (`wud.trigger.exclude=dockercompose.local`) so `deluge`, `sabnzbd`, and `speedtest-vpn` are not
  orphaned on a dead network namespace; recreate all four together after Gluetun changes;
  `deluge` and `sabnzbd` intentionally keep `./delugevpn/config` and
  `./sabnzbdvpn/config` host paths for zero-migration upgrades; all four Immich services
  (`immich-machine-learning`, `immich-postgres`, `immich-redis`, `immich-server`) share the
  dedicated `immich` bridge network for service DNS and are excluded from WUD auto-recreate
  (`immich-postgres` keeps its upstream entrypoint for `initdb`, while the other three run as
  `user: "${PUID}:${PGID}"`; `mediabox.py` enables optional `docker-compose.vaapi.yml` via
  `COMPOSE_FILE` in `.env` when `/dev/dri/renderD*` and `render`/`video` groups exist, and
  optional `docker-compose.immich-external.yml` when `IMMICH_EXTERNAL_PHOTODIR` is set (mounting
  `${IMMICH_EXTERNAL_PHOTODIR}:/external-photos:rw` in `immich-server` and
  `${IMMICH_EXTERNAL_PHOTODIR}:/data/photos:rw` in `syncthing`, preserving custom `COMPOSE_FILE`
  entries and keeping `docker-compose.override.yml` last); `syncthing` is also excluded from WUD
  auto-recreate (`wud.trigger.exclude=dockercompose.local`) so WUD does not drop the external
  library overlay mount, and mounts
  `${PHOTODIR}/library:/data/immich-library:ro` so it can mirror Immich's managed library Send-Only; VAAPI mounts `/dev/dri` with
  `RENDERGRP`/`VIDEOGRP` into `immich-server` and `plex` (setting `IMMICH_CONFIG_FFMPEG_ACCEL`/`IMMICH_CONFIG_FFMPEG_ACCEL_DECODE` on `immich-server`);
  fresh `POST /api/auth/admin-sign-up` auto-assigns `storageLabel: "admin"`, so fresh setup passes
  `replace_storage_label=True` while upgrades and `--import-immich` keep existing labels;
  `immich-server` also sets `IMMICH_CONFIG_STORAGE_TEMPLATE_*` with a hardcoded
  `'{{y}}/{{MM}}/{{filename}}'` template because Compose `${...:-...}` interpolation breaks on
  `}`, locking those fields read-only in Immich's UI; `mediabox.py --import-immich` runs
  ephemeral `ghcr.io/immich-app/immich-cli:latest` with `/import:ro` and a `chmod 600` temp
  `auth.yml` mounted via `IMMICH_CONFIG_DIR` (keeping `IMMICH_API_KEY` out of Docker `Config.Env`)
  as operator `os.getuid():os.getgid()` so it can read operator-owned source archives without
  changing host ownership);
  `wud` mounts `./docker-compose.yml`
  at `/opt/mediabox/docker-compose.yml:rw` and writes `docker-compose.yml.back`; `plex-meta-manager/`
  is shared by `kometa` (`/config`) and `kometa-quickstart` (`/kometa-config`), with
  `plex-meta-manager/config.yml.template` tracked in Git and live `plex-meta-manager/config.yml`
  gitignored (`mediabox.py` copies the template when `config.yml` is missing, and post-launch
  backfills blank tokens in an existing non-world-readable `config.yml` and empty `homepage/.env`
  keys from local service configs without overwriting existing values); `*arr` services
  and `jackett` mount `${DLDIR}/complete` (`lazylibrarian` mounts `${DLDIR}/complete/books`),
  matching `mediabox.py`'s `complete`, `complete/books`, and `incomplete` directories (existing
  `${DLDIR}/completed` folders are left intact on upgrades), while optional `MEDIAROOT` activates
  `docker-compose.unified-media.yml` via `COMPOSE_FILE` to mount `${MEDIAROOT}:/data` across
  downloaders, `*arr`, and `plex` for hardlinks and atomic moves; `backrest` is excluded from WUD
  auto-recreate (`wud.trigger.exclude=dockercompose.local`) so WUD does not drop optional
  `docker-compose.backrest-repos.yml`'s `/repos:rw` mount (activated when `BACKREST_REPOS_DIR` is
  set).

### Workflow

1. **Validate every change before finishing** — always run `dagger check` (covers Python 3.12
   tests + coverage, Ruff lint/format, Mypy, ShellCheck, Gitleaks, YAML, and
   `docker compose config -q`; auto-format with
   `dagger generate -y 'dag://#RuffProject.format&ruff-project=.'`). Never skip `dagger check`
   because a sandbox blocks container-engine access; retry outside the sandbox instead. Use the
   manual commands in `## Setup` only when Dagger or Docker is genuinely unavailable on the host.
2. **Tests first for testable logic.** Run `python3 -m unittest discover -s tests -v` after editing
   helper logic in `lib/`; when adding tests or non-trivial script logic, write the failing test
   first, run it, show the failure, and **stop for the user's approval before writing production
   code** (also for a bug reported in work just done, and again when a second place needs a change
   mid-task). Break every new test on purpose to confirm it catches regressions.
3. **Verify UI changes visually** (for example, Homepage cards or service web UIs when running the
   stack): screenshot before claiming a UI works, and check layout, links, and scrolling in Firefox
   too, the user's main browser.
4. **One concern per commit.** `git commit -- <paths>` commits those paths only.
5. **End every change summary with "Try it in the app"**: start-up or validation commands, where
   to go, what to do, and what to expect. Where nothing is visible in a browser, say so and give
   the validation commands to run. Claim only what was verified.

### Adversarial review

- **[`ADVERSARIAL_REVIEW.md`](ADVERSARIAL_REVIEW.md) is how a change is reviewed, by an external
  agent the user starts; never run a review yourself.** A review is costly, so **advise one by
  risk, naming the commits to review**:
  - **Always:** Docker socket mounts, Linux capabilities (`cap_add`), host networking or PID
    namespaces, VPN/network config (`gluetun`, `deluge`, `sabnzbd`, `speedtest-vpn`, `lib/vpn.py`), credential
    handling (`.env`, `beszel/.env`, `homepage/.env`, `immich/.env`, `ntfy/.env`, `wud/.env`, `gluetun/.env`,
    `gluetun/deluge.env`, `gluetun/auth/config.toml`), destructive or state-migrating changes in
    `mediabox.py`/`change_vpn.py`, or a new container image or tool.
  - **Worth one:** WUD auto-update changes, or a change spanning `docker-compose.yml`,
    `mediabox.py`, and `prep/` across multiple services.
  - **Never:** documentation, wording, icons, `.gitignore` updates, or Kometa collection tweaks.
  - **One per branch**, once its risky work is done, unless a change is security-critical.
- **The report is written to `reviews/` (gitignored)**, as `ADVERSARIAL_REVIEW.md` instructs. Fix
  its findings by the workflow above, then delete it.

### Asking the user

- **Search before asking**: check `README.md`, `AGENTS.md`, `docker-compose.yml`, `mediabox.py`,
  and `git log` for existing conventions and prior decisions before asking.
- **Frame design questions clearly**: define unfamiliar terms by what they are for with a concrete
  example (never just an abbreviation's expansion), separate what upstream images or Docker Compose
  decide from what is open to choose, and give each option's security, maintenance, and operational
  consequences. **Read all notes on an answer.**

### Commits

- **An imperative subject naming the user-visible or stack change and its purpose** — never
  `Update code` or `Fix issue`, and no conventional-commit prefixes. A meaningful change gets **one
  body paragraph of about 5 lines**: the problem, the reason for the approach, and any
  compatibility or security impact. Do not restate the diff or list every file. Wrap it at 80
  columns, and name services and behaviour in Mediabox's terms.
- **Never commit without the user's review.** Show the full draft message and the staged summary,
  naming each file the subject does not explain, and ask "Shall I commit this?". **Only an explicit
  "yes", "go ahead" or "do it" in reply approves**; an answer asking for changes means ask again.

## Setup

Target runtime is Ubuntu Server 24.04+ with Python 3.12+ (stdlib only), Docker Engine, Docker
Compose v2 plugin (`docker compose`), `git`, `curl`, `openssl`, `openssh-client`, and the non-root
`mediabox` system account in the `docker` group (see `README.md`).

Validation commands safe to run in a checkout without starting the stack:

- Full containerised CI suite via Dagger v1.0.0 (tests + coverage, Ruff lint/format, Mypy,
  ShellCheck, YAML, and `docker compose config -q`):
  ```bash
  dagger check
  ```
- Python and shim syntax and unit tests (without Dagger):
  ```bash
  bash -n mediabox.sh change_vpn.sh
  python3 -m py_compile mediabox.py change_vpn.py setup_syncthing_client.py lib/*.py tests/*.py
  python3 -m unittest discover -s tests -v
  ```
- YAML syntax:
  ```bash
  python3 -c 'import glob, yaml
  for p in ["docker-compose.yml", "docker-compose.vaapi.yml", "docker-compose.immich-external.yml", "docker-compose.unified-media.yml", "docker-compose.backrest-repos.yml", *glob.glob("prep/*.yaml"), *glob.glob("plex-meta-manager/*.yml"), "plex-meta-manager/config.yml.template"]:
      yaml.safe_load(open(p))'
  ```
- Compose config validation (use a temporary env file outside the repo and remove any temporary
  `beszel/.env`, `homepage/.env`, `immich/.env`, `recyclarr/.env`, `wud/.env`, `gluetun/.env`, and `gluetun/deluge.env` placeholders
  afterwards if absent):
  ```bash
  docker compose --env-file /tmp/mediabox.env config -q
  docker compose -f docker-compose.yml -f docker-compose.vaapi.yml -f docker-compose.immich-external.yml -f docker-compose.unified-media.yml -f docker-compose.backrest-repos.yml --env-file /tmp/mediabox.env config -q
  ```
