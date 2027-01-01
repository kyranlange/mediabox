# Mediabox Implementation Plan & Backlog

Running project backlog, decisions, and phased implementation roadmap for Mediabox across sessions.

---

## Decisions

- **Stack structure:** Keep one flat always-on stack (no Compose `profiles`) with existing optional services retained (`kometa`, `kometa-quickstart`, `portainer`, `metube`, `lidarr`, `lazylibrarian`, `jellyfin` commented out, and Gluetun's authenticated `:8118` HTTP proxy).
- **WUD update policy:** Keep current auto-recreate behaviour and add `wud.trigger.exclude=dockercompose.local` to `syncthing` so WUD never strips `docker-compose.immich-external.yml`'s `/data/photos:rw` mount.
- **Networking & HTTPS:** Keep plain HTTP on LAN ports + Tailscale Serve for remote HTTPS (no Caddy reverse proxy). Move internal Docker API access (`dockerproxy`) off the LAN onto an internal Compose network.
- **Monitoring & logs:** Drop `netdata`; keep `glances` (hardened via `dockerproxy`), and add **Beszel** (MIT, host + per-container metrics/history/alerts) and **Dozzle** (MIT, live container logs via `dockerproxy`).
- **Backups:** Add **Backrest** (GPLv3, Restic Web UI) to browse/check/prune the laptop's existing Restic repo on the NAS and optionally run daily encrypted snapshots of Mediabox DBs/configs alongside existing weekly `rdiff-backup` to external drives.
- **Alerting & uptime:** Add **ntfy** (Apache-2.0 / GPLv2, mobile push inbox) and **Uptime Kuma** (MIT, HTTP/service outage checks + status dashboard).
- **Media stack upgrades:** Replace `jackett` → **Prowlarr** (GPL-3.0) and `ombi` → **Seerr** (MIT); add **Bazarr** (GPL-3.0), **Cleanuparr** (GPL-3.0-or-later), and **Recyclarr v9** (MIT, selected over AGPL-3.0 Profilarr for declarative YAML and zero published ports; do not enable both against the same `*arr` instance).
- **Download layout:** Reconcile `complete` vs `completed` non-destructively, plus design an opt-in unified `/data` mount layout for zero-copy hardlinks and atomic moves.

---

## Phased Roadmap

### Phase 1: Security & Critical Bug Fixes *(Done)*

- **Adversarial review:** Always required (Docker socket proxy, VPN firewall ports, container privilege changes, WUD/env handling).

- [x] **P1-1: Isolate `dockerproxy` off the LAN (`:2375`)** (`docker-compose.yml`, `prep/docker.yaml`, `README.md`, `architecture.md`)
  - Remove `ports: ['${IP_ADDRESS}:2375:2375']` from `dockerproxy` so LAN devices cannot query `GET /containers/{id}/json` and read `Config.Env` secrets (`PIAUNAME`, `PIAPASS`, `WIREGUARD_PRIVATE_KEY`, `DB_PASSWORD`, `HOMEPAGE_VAR_*`, `WUD_AUTH_ADMIN_PASSWORD`, `APP_KEY`).
  - Place `dockerproxy`, `homepage`, `glances` (and future `beszel-agent`, `dozzle`) on a dedicated internal Compose network (`dockerproxy`) and update `prep/docker.yaml` to `host: dockerproxy`.
- [x] **P1-2: Prevent WUD from stripping `syncthing`'s external photo mount** (`docker-compose.yml`, `AGENTS.md`, `README.md`)
  - Add `wud.watch=true` and `wud.trigger.exclude=dockercompose.local` to `syncthing` so WUD watches updates without recreating `syncthing` from `docker-compose.yml` alone (which drops `docker-compose.immich-external.yml`'s `/data/photos:rw` mount).
- [x] **P1-3: Fix Gluetun `FIREWALL_INPUT_PORTS` for `speedtest-vpn`** (`docker-compose.yml`)
  - Replace host port `8766` with container port `80` in `FIREWALL_INPUT_PORTS` (`8112,8118,58846,8080,8090,80`) so container-side firewall rules match `speedtest-vpn`'s listener.
- [x] **P1-4: Harden container privileges & remove `glances` direct socket mount** (`docker-compose.yml`, `mediabox.py`)
  - Run `audiobookshelf` as `user: "${PUID}:${PGID}"` with `security_opt: [no-new-privileges:true]` (ensure host dir write checks cover `./audiobookshelf` and `./audiobookshelf/metadata`).
  - Switch `glances` from `/var/run/docker.sock:ro` to `DOCKER_HOST=tcp://dockerproxy:2375` over the `dockerproxy` network.
  - Add `security_opt: [no-new-privileges:true]` to non-s6 containers (`metube`, `kometa`, `dockerproxy`; verify `flaresolverr` and `kometa-quickstart` compatibility).
- [x] **P1-5: Tighten CI security checks** (`.dagger/modules/ci/src/ci/__init__.py`, `ruff.toml`)
  - Enable Ruff security rules (`S` / Bandit subset) and add a containerised secret scanner (e.g. `gitleaks`) to `dagger check`.

### Phase 2: Compose Hygiene, Storage, Hardlinks & VAAPI *(Done)*

- **Adversarial review:** Worth one (multi-service `docker-compose.yml`, `docker-compose.vaapi.yml`, and `mediabox.py` storage mount changes).

- [x] **P2-1: Reconcile download directory naming (`complete` vs `completed`) and add opt-in unified `/data` layout** (`docker-compose.yml`, `docker-compose.unified-media.yml`, `mediabox.py`, `architecture.md`, `README.md`)
  - Align `mediabox.py` and `docker-compose.yml` non-destructively on existing deployments (preserving live paths while eliminating `root:root` auto-created `complete/` mismatches).
  - Add an opt-in unified media root overlay (e.g. `${MEDIAROOT}:/data`) so Deluge/SABnzbd/`*arr` on the same filesystem can use zero-copy hardlinks and instant atomic moves.
- [x] **P2-2: Enable VAAPI hardware transcoding for Plex** (`docker-compose.vaapi.yml`, `architecture.md`)
  - Extend `docker-compose.vaapi.yml` to pass `/dev/dri` and `RENDERGRP`/`VIDEOGRP` to `plex` alongside `immich-server`.
- [x] **P2-3: Add Docker log rotation and container memory limits** (`docker-compose.yml`, `architecture.md`)
  - Add a shared YAML anchor for `logging` (`json-file`, `max-size: "10m"`, `max-file: "3"`) across services so logs cannot exhaust host disk.
  - Add configurable memory limits (or override guidance) for bursty workloads (`immich-machine-learning`, `plex`).
- [x] **P2-4: Migrate flat `network_mode: "bridge"` services to a dedicated Compose network** (`docker-compose.yml`, `architecture.md`, `README.md`)
  - Move standard bridge services onto a named `mediabox` network for container-name DNS and cleaner isolation from Docker's default bridge.
- [x] **P2-5: Standardise images, tags, timezones, ordering, and legacy files** (`docker-compose.yml`, `prep/`)
  - Switch `linuxserver/*:latest` to `lscr.io/linuxserver/*:latest` (avoids Docker Hub pull rate limits).
  - Tag `kometa` explicitly (`kometateam/kometa:latest`).
  - Standardise `TZ=${TZ}` and `/etc/localtime:/etc/localtime:ro` across all services.
  - Restore strict alphabetical ordering in `docker-compose.yml` (`kometa`, `kometa-quickstart`, `wud`).
  - Audit and clean up obsolete assets (`prep/mediaboxconfig.html`, unused icons in `prep/icons/`).

### Phase 3: Monitoring, Logs, Alerting & Backups

- **Adversarial review:** Always required (new container images, Docker socket proxy endpoints, backup/NAS mounts, notification credentials).

- [x] **P3-1: Replace `netdata` with Beszel + Dozzle** (`docker-compose.yml`, `mediabox.py`, `lib/migrate.py`, `prep/services.yaml`, `README.md`)
  - Retire `netdata` cleanly via `LEGACY_CONTAINERS` (eliminating `docker.sock:rw`, `SYS_PTRACE`, and `apparmor:unconfined`).
  - Add **Beszel** (`henrygd/beszel` hub + `henrygd/beszel-agent`, **MIT**) connected to `dockerproxy` via `DOCKER_HOST` (zero direct `docker.sock` mount) with `chmod 600` secret env and Homepage card/widget.
  - Add **Dozzle** (`amir20/dozzle:latest`, **MIT**) connected to `dockerproxy` via `DOCKER_HOST` (read-only container logs, `prep/icons/dozzle.png` already bundled).
- [x] **P3-2: Add ntfy & Uptime Kuma for proactive alerting** (`docker-compose.yml`, `mediabox.py`, `change_vpn.py`, `prep/services.yaml`, `README.md`)
  - Add **ntfy** (`binwiederhier/ntfy`, **Apache-2.0 / GPLv2**) bound to `${IP_ADDRESS}` with auth/access control configured.
  - Add **Uptime Kuma** (`louislam/uptime-kuma`, **MIT**) with Homepage widget.
  - Wire optional ntfy triggers into WUD (notifying on updates for excluded containers: `backrest`, `gluetun`, `immich-server`, `immich-machine-learning`, `syncthing`), `change_vpn.sh --if-unhealthy` failures, Beszel, and Backrest.
- [x] **P3-3: Add Backrest (Restic Web UI)** (`docker-compose.yml`, `mediabox.py`, `prep/services.yaml`, `README.md`, `architecture.md`)
  - Add **Backrest** (`garethgeorge/backrest`, **GPLv3**) running non-root (`${PUID}:${PGID}`) with `no-new-privileges:true`, optional mount for the laptop's existing Restic repo on the NAS (browse/restore/check/prune without interfering with laptop backup locks), and optional daily encrypted snapshots of Mediabox DBs/configs (e.g. `${PHOTODIR}/backups`, `*arr` configs, `*.env`) alongside existing weekly `rdiff-backup`.

### Phase 4: Media Stack Upgrades & Automation

- **Adversarial review:** Always required (new container images, credential/API key discovery, legacy container retirement).

- [x] **P4-1: Replace Jackett with Prowlarr** (`docker-compose.yml`, `mediabox.py`, `lib/discovery.py`, `lib/migrate.py`, `prep/services.yaml`, `README.md`)
  - Added **Prowlarr** (`lscr.io/linuxserver/prowlarr:latest`, **GPL-3.0**) side-by-side alongside `jackett` (`:9696` vs `:9117`) with `config.xml` `<ApiKey>` auto-discovery, Homepage widget (`prep/icons/prowlarr.png` bundled), `/api/v1/notification` `ntfy` wiring, FlareSolverr proxy docs, and secret-free Jackett indexer checklist; retire `jackett` via `LEGACY_CONTAINERS` in a follow-up commit once indexers are migrated.
- [x] **P4-2: Replace Ombi with Seerr** (`docker-compose.yml`, `mediabox.py`, `lib/migrate.py`, `lib/discovery.py`, `prep/services.yaml`, `README.md`)
  - Retired `ombi` via `LEGACY_CONTAINERS` and added **Seerr** (`ghcr.io/seerr-team/seerr:latest`, **MIT**, `:5055`, non-root `init: true`, `seerr/config` tightened to `2770`) with `settings.json` API key auto-discovery and Homepage widget (`HOMEPAGE_VAR_SEERR_API_KEY`).
- [x] **P4-3: Add Bazarr (subtitles)** (`docker-compose.yml`, `docker-compose.unified-media.yml`, `mediabox.py`, `lib/discovery.py`, `prep/services.yaml`, `README.md`)
  - Added **Bazarr** (`lscr.io/linuxserver/bazarr:latest`, **GPL-3.0**, `:6767`, `${MOVIEDIR}:/movies`, `${TVDIR}:/tv`, unified `/data` overlay) with `config/config.yaml` `auth.apikey` auto-discovery and Homepage widget (`HOMEPAGE_VAR_BAZARR_API_KEY`).
- [x] **P4-4: Add Cleanuparr (queue hygiene)** (`docker-compose.yml`, `mediabox.py`, `prep/services.yaml`, `README.md`)
  - Added **Cleanuparr** (`ghcr.io/cleanuparr/cleanuparr:latest`, **GPL-3.0-or-later**, `:11011`, `./cleanuparr:/config` tightened to mode `2770`, no default `/downloads` mount, Homepage card).
- [x] **P4-5: Add TRaSH Guides sync (Recyclarr / Profilarr)** (`docker-compose.yml`, `mediabox.py`, `lib/env.py`, `lib/recyclarr.py`, `README.md`, `architecture.md`, `AGENTS.md`)
  - Selected **Recyclarr v9** (`ghcr.io/recyclarr/recyclarr:9`, **MIT**, headless non-root with `no-new-privileges`, `recyclarr/.env` `chmod 600`, `recyclarr/config` mode `2770`); Profilarr is **AGPL-3.0**. Seeded active `Space-Efficient 1080p` HEVC/x265 defaults (`preferred_ratio: 0.0`, `score: 250`, no library-wide re-search) with `secrets.yml` auto-backfill and passive RSS upgrades.

### Phase 5: Operations, Diagnostics & Code Modularity

- **Adversarial review:** Worth one (refactoring `mediabox.py` and adding new CLI flags).

- [x] **P5-1: Add `./mediabox.sh --doctor` (read-only health, security & permission audit)** (`mediabox.py`, `lib/doctor.py`, `README.md`)
  - Checks secret file modes (`0600` strict, `0640` group-owned by `mediabox`), `0700` `gluetun/auth`, non-world-readable private directories, and symlinks, `mediabox` mount writability (including nested `audiobookshelf/` files), Gluetun tunnel health + forwarded port, WUD exclusions and `COMPOSE_FILE` order, deduplicated disk space, and stale legacy items without stopping containers.
- [x] **P5-2: Modularise `mediabox.py` and add non-disruptive subcommands** (`mediabox.py`, `lib/storage.py`, `lib/prompts.py`, `lib/provision.py`, `.dagger/modules/ci/src/ci/__init__.py`)
  - Added `--sync-homepage`, `--discover-keys`, entrypoint CI coverage (`--source=lib,mediabox,change_vpn,setup_syncthing_client`), and split `mediabox.py` into `lib/storage.py`, `lib/prompts.py`, and `lib/provision.py` with shared key-discovery/Recyclarr sync helpers.
- [x] **P5-3: Expand API key auto-discovery** (`lib/discovery.py`)
  - Post-launch discovery covers Prowlarr `config.xml`, Bazarr `config/config.yaml`, and Seerr `settings.json` (plus Radarr, Sonarr, Lidarr, SABnzbd, Tautulli, Plex, and Syncthing).

---

## Completed

- [x] Replace archived binhex VPN images with Gluetun, Deluge, and SABnzbd (`37dc700`, `7b1e98a`).
- [x] Rewrite Mediabox setup scripts in stdlib-only Python 3 with thin `.sh` shims, safe `.env` preservation, legacy container retirement, Deluge/Jackett JSON patching, Homepage `HOMEPAGE_VAR_*` + 3-way merge, and Kometa `config.yml.template` (`harden-mediabox-upgrade` Phases 1–4, merged to `main`).
- [x] Set up Dagger v1.0.0 CI (`dagger check` + `.github/workflows/ci.yml`) with unit tests + `lib/` coverage, Ruff, Mypy, ShellCheck, YAML, and `docker compose config -q`.
- [x] Auto-discover local service API keys post-launch (`lib/discovery.py`) for Radarr, Sonarr, Lidarr, SABnzbd, Tautulli, Plex, and Syncthing, plus Plex `*.plex.direct` TLS setup and Speedtest API v2 token minting.
- [x] Audit and remove unused `.env` / Compose fields (`PMSTAG`, `PWD`, `LOCALUSER`, ignored Plex `ports:`).
- [x] Switch Gluetun to PIA WireGuard with automated refresh (`--refresh` / `--if-unhealthy`), 25s keepalive, gateway rotation, and VPN Speedtest Tracker (`speedtest-vpn`).
- [x] Add Immich photo/video library with dedicated `immich` network, non-root execution, VAAPI hardware transcoding overlay, `YYYY/MM` storage template, `PHOTODIR` migration, external photo library + exclusions, and containerised `--import-immich` helper.
- [x] Add Syncthing service with automated NAS folder provisioning (`immich-library` Send-Only, `external-photos` Send & Receive), GUI auth prompt, Linux laptop setup helper (`setup_syncthing_client.py`), and Tailscale remote-access/sharing docs.
