# Mediabox Implementation Plan & Backlog

Running project backlog and implementation tracker for Mediabox across sessions.

---

## Active Work

### `mediabox.sh` Upgrade & Hardening (`branch: harden-mediabox-upgrade`)

Goal: Make `mediabox.sh` safe and idempotent for upgrading a long-running, pre-Gluetun, manually-updated deployment (as well as fresh installs) without losing configuration or secrets.

#### Decisions

- **Implementation language:** Stdlib-only Python 3 (Python 3.12+ on Ubuntu 24.04+ with zero external packages) in `lib/*.py`, `mediabox.py`, and `change_vpn.py`, keeping thin `./mediabox.sh` and `./change_vpn.sh` `exec python3` shims so existing CLI entrypoints stay unchanged.
- **Git self-update:** Drop automatic `git stash` / `git pull` / self-re-exec from `mediabox.sh`. Update the checkout with `git pull` manually before running `./mediabox.sh`.
- **Homepage updates:** Use 3-way merge (`git merge-file`) against saved rendered baselines in `homepage/.base/`, with a safe fallback (leave live `homepage/*.yaml` untouched and write `homepage/*.yaml.new` on first upgrade or conflict). Move widget API keys/passwords to `HOMEPAGE_VAR_*` in a gitignored `chmod 600` `homepage/.env`.
- **Kometa config:** Convert tracked `plex-meta-manager/config.yml` to `plex-meta-manager/config.yml.template` and gitignore `plex-meta-manager/config.yml` so live tokens and Kometa Quickstart edits never conflict with `git pull`.

#### Phase 1: Core `mediabox.py` Upgrade Flow, `.env` Preservation, and Host Detection *(done — ready for commit)*

- **Commit scope:** `mediabox.py`, `change_vpn.py`, `mediabox.sh`, `change_vpn.sh`, `lib/*.py`, `tests/*.py` (removing `lib/vpn.sh`, `tests/test_vpn_scripts.sh`), `.gitignore`, `README.md`, `AGENTS.md`
- **Adversarial review:** Required (credentials and state-migrating changes in `mediabox.py`)

- [x] **P1-1: Drop Git self-update and anchor working directory** (`mediabox.py`)
  - `os.chdir(REPO_ROOT)` at startup so relative paths work from any CWD.
  - Non-root check returns exit status `1`.
  - Removed `git stash`, `git pull`, `git diff-tree`, `1.env` handoff, and self-re-exec.
  - Detect existing deployments directly via `Path(".env").is_file()`.
- [x] **P1-2: Add tested `.env` parsing, preservation, and safe serialization helpers** (`lib/env.py`, `mediabox.py`)
  - Parse existing `.env` with exact `KEY=` matching (preserving `=` in passwords/tokens/`APP_KEY`).
  - Preserve `APP_KEY` (Speedtest-Tracker) and extra user-defined keys verbatim while dropping deprecated `VPN_REMOTE`.
  - Quote/escape `.env` values safely for Docker Compose dotenv parsing (protecting `$`, `#`, spaces, and quotes).
  - Write `CPDAEMONUN` and `CPDAEMONPASS` together with the rest of `.env`.
  - Preserve existing `.env` permissions on atomic rewrite so WUD's `./.env:/opt/mediabox/.env:ro` mount stays readable.
- [x] **P1-3: Fix upgrade prompt bugs and backup ordering** (`lib/system.py`, `mediabox.py`)
  - Replaced broken Bash `read` prompts with `prompt_yes_no` (`y`/`Y`/`n`/`N` and safe defaults on Enter).
  - Prompt specifically when a legacy `.env` is missing `PODCASTDIR`.
  - Use `getpass.getpass` for PIA and Deluge daemon passwords.
  - Complete all prompts and credential generation (`wud/.env` and `gluetun/*`) before stopping containers or backing up `.env`.
  - Copy `.env` backup to `historical/env_files/%Y-%m-%d_%H:%M:%S.env` and atomically replace `.env` so `.env` is never missing on cancel/failure.
- [x] **P1-4: Create `wud/.env` securely before `docker compose stop`** (`lib/env.py`, `mediabox.py`)
  - Create `wud/store` and `wud/.env` (`O_NOFOLLOW`, atomic `0600`) before `docker compose stop`.
  - Report non-zero exit status from `docker compose stop`.
- [x] **P1-5: Fix host group, timezone, IP, and CIDR detection** (`lib/system.py`, `mediabox.py`)
  - Query `grp.getgrnam` for `video`, `render`, and `docker`.
  - Resolve `TZ` on Ubuntu 24.04+ via `timedatectl` -> `/etc/localtime` symlink -> `/etc/timezone`.
  - Detect primary IPv4 via `ip -j -4` and mask exact CIDR with `ipaddress.IPv4Interface`.

#### Phase 2: Safe Container Migration, Deluge/Jackett Config, and Ownership Checks *(done — ready for commit)*

- **Commit scope:** `mediabox.py`, `lib/migrate.py`, `tests/test_migrate.py`, `implementation-plan.md`
- **Adversarial review:** Required (VPN migration and container state changes)

- [x] **P2-1: Gracefully stop retired containers before removal** (`lib/migrate.py`, `mediabox.py`)
  - Run `docker stop` before `docker rm` for present legacy containers (`muximux`, `delugevpn`, `sabnzbdvpn`, `homer`, `ouroboros`, `plex-meta-manager`) instead of `docker rm -f` (`SIGKILL`).
  - Avoid nesting `muximux/` inside `historical/muximux/` when the destination already exists (`archive_legacy_dir`).
- [x] **P2-2: Fix Deluge migration, `auth` deduplication, and ordering** (`lib/migrate.py`, `mediabox.py`)
  - Parse Deluge 2.x concatenated two-object JSON cleanly and clear any stale IP literal in `"listen_interface"` left by `binhex/arch-delugevpn` (preserving `"tun0"` and `""`).
  - Preserve existing `"move_completed"` on upgrades (only set `true` on fresh installs).
  - Update `delugevpn/config/auth` while `deluge` is stopped and only append `$daemonun:$daemonpass:10` if the username is absent.
  - Print a security warning listing obsolete OpenVPN `credentials.conf` / `*.ovpn` files left under `delugevpn/config/openvpn/` and `sabnzbdvpn/config/openvpn/`.
- [x] **P2-3: Bound Jackett/Homepage waits and fix `FlareSolverrUrl` update** (`lib/migrate.py`, `mediabox.py`)
  - Replace unbounded wait loops for Jackett and Homepage with `wait_for_file(..., timeout=120.0)` and clear log hints.
  - Update Jackett's `FlareSolverrUrl` via JSON parsing (handling fresh `null` and existing URLs).
- [x] **P2-4: Audit host `$USER` vs `mediabox` (`PUID:PGID`) permissions** (`lib/migrate.py`, `mediabox.py`)
  - Catch and report `PermissionError` clearly on post-launch edits (`delugevpn/config`, `jackett/Jackett`, `homepage`).
  - Create `${BOOKDIR}/Audio Books` in `mediabox.py` (matching `docker-compose.yml`) so Docker does not auto-create it as `root:root`.
  - Audited `qmcgaw/gluetun`: runs as root inside the container and only applies `PUID`/`PGID` to files Gluetun writes, not mounted `/gluetun/auth/config.toml`.
  - Warn with exact `sudo chown` commands when `./metube`, `./plex-meta-manager`, or `${BOOKDIR}/Audio Books` lack `mediabox` (`PUID:PGID`) write access.

#### Phase 3: Homepage `HOMEPAGE_VAR_*` Secrets and 3-Way Merge *(done — ready for commit)*

- **Commit scope:** `docker-compose.yml`, `mediabox.py`, `lib/homepage.py`, `tests/test_homepage.py`, `prep/services.yaml`, `prep/settings.yaml`, `.dagger/modules/ci/src/ci/__init__.py`, `README.md`, `AGENTS.md`, `implementation-plan.md`
- **Adversarial review:** Worth one (multi-service change spanning `docker-compose.yml`, `mediabox.py`, `prep/`, and credential file)

- [x] **P3-1: Fix `prep/settings.yaml` hostname placeholder** (`prep/settings.yaml#L5`)
  - Changed `title: thisishost Media Box` to `title: thishost Media Box`.
- [x] **P3-2: Move Homepage widget secrets to `homepage/.env` (`HOMEPAGE_VAR_*`)** (`docker-compose.yml`, `prep/services.yaml`, `lib/homepage.py`, `mediabox.py`)
  - Added `env_file: ./homepage/.env` to `homepage` in `docker-compose.yml`.
  - Created `ensure_homepage_env` (`O_NOFOLLOW`, `chmod 600`, gitignored) generating starter `HOMEPAGE_VAR_*` keys for all 11 widget services without rotating existing entries.
  - Updated `prep/services.yaml` to reference `"{{HOMEPAGE_VAR_*}}"` and removed `$daemonpass` substitution.
  - Ensured `homepage/.env` exists before `docker compose stop` and `docker compose up`.
  - Documented in `README.md` that `HOMEPAGE_VAR_DELUGE_PASSWORD` is the Deluge Web UI password.
- [x] **P3-3: Implement tested 3-way merge for `homepage/*.yaml` with `.new` fallback** (`lib/homepage.py`, `tests/test_homepage.py`, `mediabox.py`)
  - Implemented `render_homepage_template` (literal `locip`/`thishost` substitution) and `sync_homepage_file` (`git merge-file` against `homepage/.base/` with `.new` safe fallback on first upgrade or conflict).
  - Synced `homepage/*.yaml` before `docker compose up` (while `homepage` is stopped) with `PermissionError` handling and `diff -u` instructions.
  - Updated `.dagger/modules/ci/src/ci/__init__.py` (`git` in `python_env` and `homepage/.env` placeholder in `yaml_and_compose`), `README.md`, and `AGENTS.md`.

#### Phase 4: Kometa `config.yml.template` Conversion *(done — ready for commit)*

- **Commit scope:** `plex-meta-manager/config.yml.template` (renamed from `config.yml`), `.gitignore`, `lib/migrate.py`, `tests/test_migrate.py`, `mediabox.py`, `.dagger/modules/ci/src/ci/__init__.py`, `README.md`, `AGENTS.md`, `implementation-plan.md`
- **Adversarial review:** Never (branch-wide review covers Phases 1–3)

- [x] **P4-1: Rename `plex-meta-manager/config.yml` to `config.yml.template`** (`plex-meta-manager/config.yml.template`, `.gitignore`)
  - Renamed `plex-meta-manager/config.yml` to `plex-meta-manager/config.yml.template`.
  - Added `plex-meta-manager/config.yml` to `.gitignore` so live tokens and Kometa Quickstart edits stay untracked.
- [x] **P4-2: Initialise `plex-meta-manager/config.yml` safely in `mediabox.py`** (`lib/migrate.py`, `tests/test_migrate.py`, `mediabox.py`, `.dagger/modules/ci/src/ci/__init__.py`, `README.md`, `AGENTS.md`)
  - Replaced hardcoded `192.168.1.10` with `locip` in `config.yml.template`.
  - Added `ensure_kometa_config` to render `config.yml.template` with `locip` and optional hidden token prompts (`plex`, `tmdb`, `tautulli`, `radarr`, `sonarr`) only when `config.yml` is missing, never overwriting an existing live `config.yml`.
  - Added `plex-meta-manager/config.yml.template` to CI YAML validation and documented the one-time server migration step in `README.md` and `AGENTS.md`.

#### Live-Server Pre-Gluetun Upgrade Runbook

Follow these precautions on the existing server **before** running the updated `mediabox.sh` (the old `mediabox.sh` currently on the server still has the broken self-update and overwrite bugs):

1. Back up live configs outside the repo: `.env`, `homepage/`, `plex-meta-manager/config.yml`, `delugevpn/config/core.conf`, and `delugevpn/config/auth`.
2. Run `git status` and `git diff` on the server to inspect any manual edits to tracked files (`docker-compose.yml`, `prep/services.yaml`, `plex-meta-manager/config.yml`).
3. **Do not run the old `./mediabox.sh` to self-update**; pull updates with `git pull` first.
4. After pulling Phase 4 (`config.yml` -> `config.yml.template`), restore your backed-up `plex-meta-manager/config.yml` as an untracked file.
5. Verify `APP_KEY` is present in `.env` before running the updated `./mediabox.sh`.
6. Run `./mediabox.sh` and pick a PIA port-forwarding region when prompted.
7. Verify post-upgrade: `gluetun` health and VPN IP, `deluge` port forwarding and peers (confirm `listen_interface` is empty), `sabnzbd` downloads, `speedtest-tracker`, `kometa`, `wud` dashboard, and `homepage` widgets.
8. Migrate existing Homepage widget API keys from `homepage/services.yaml` into `homepage/.env` (`HOMEPAGE_VAR_*`) and merge new service cards (`Gluetun`, `WUD`, `Kometa Quickstart`) from `homepage/services.yaml.new`.
9. Remove obsolete plaintext OpenVPN credential files from `delugevpn/config/openvpn/` and `sabnzbdvpn/config/openvpn/` once Gluetun is confirmed working.

---

## Backlog

Future project workstreams and known tech debt to prioritise after active work:

- [ ] **Auto-discover local service API keys post-launch**: Read generated API keys/tokens from local service configs (`radarr/config.xml`, `sonarr/config.xml`, `lidarr/config.xml`, `sabnzbdvpn/config/sabnzbd.ini`, `tautulli/config.ini`, `plex/.../Preferences.xml`) after startup to pre-fill `homepage/.env` (`HOMEPAGE_VAR_*`) and optionally `plex-meta-manager/config.yml`, handling container `mediabox`-owned permission constraints cleanly.
- [ ] **Reconcile download directory naming (`complete` vs `completed`)**: `*arr` services and `jackett` mount `${DLDIR}/complete` in `docker-compose.yml`, while `mediabox.py` creates `completed` and `incomplete`. Decide whether to standardise with a non-destructive migration or document explicitly.
- [x] **Audit unused `.env` / Compose fields**: Dropped `PMSTAG` (keeping `plexinc/pms-docker:latest`), `PWD`, and `LOCALUSER` via `DEPRECATED_ENV_KEYS`; generated Speedtest-Tracker's `APP_KEY` when missing (preserving existing values); switched `DISPLAY_TIMEZONE` to `${TZ}` and fixed YAML quoting on `SPEEDTEST_SCHEDULE`; removed ignored `ports:` under Plex's `network_mode: "host"`.
- [ ] **Audit direct Docker socket mounts**: Review `glances` (`/var/run/docker.sock:ro`), `netdata` (`/var/run/docker.sock:rw`), `portainer`, and `wud` against `dockerproxy` where feasible.

---

## Completed

- [x] Replace archived binhex VPN images with Gluetun, Deluge, and SABnzbd (`37dc700`, `7b1e98a` on `main`).
- [x] Phase 1: Rewrite Mediabox setup scripts in stdlib-only Python 3 with thin `.sh` shims and hardened upgrades (`c0a4e9b` on `harden-mediabox-upgrade`).
- [x] Set up Dagger v1.0.0 CI (`dagger check` + `.github/workflows/ci.yml`) running unit tests with `lib/` coverage, Ruff lint/format, Mypy, ShellCheck, YAML, and `docker compose config -q` (`f82cb45` on `harden-mediabox-upgrade`).
- [x] Phase 2: Safe legacy container retirement, Deluge/Jackett JSON patching, bounded waits, and permission audits (`dadd517` on `harden-mediabox-upgrade`).
- [x] Phase 3: Homepage `HOMEPAGE_VAR_*` secrets in `chmod 600` `homepage/.env`, `thishost` fix, and 3-way merge with `.new` safe fallback (`4fad427` on `harden-mediabox-upgrade`).
- [x] Phase 4: Convert `plex-meta-manager/config.yml` to tracked `config.yml.template`, gitignore live `config.yml`, and initialise only when missing.
