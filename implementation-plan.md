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

#### Phase 2: Safe Container Migration, Deluge/Jackett Config, and Ownership Checks

- **Commit scope:** `mediabox.sh`, `lib/`, `tests/`
- **Adversarial review:** Required (VPN migration and container state changes)

- [ ] **P2-1: Gracefully stop retired containers before removal** (`mediabox.sh#L310-L315`)
  - Run `docker stop` before `docker rm` for `delugevpn` and `sabnzbdvpn` (instead of `docker rm -f` / `SIGKILL`) so Deluge fastresume/state and SABnzbd DB flush cleanly.
  - Detect and warn/gracefully stop other retired containers (`homer`, `ouroboros`, `plex-meta-manager`) if running outside the current Compose project.
  - Avoid nesting `muximux/` inside `historical/muximux/` if the destination already exists.
- [ ] **P2-2: Fix Deluge migration, `auth` deduplication, and ordering** (`mediabox.sh#L336-L355`)
  - Clear any stale `tun0` IP in `"listen_interface"` in `delugevpn/config/core.conf` left by `binhex/arch-delugevpn` while `deluge` is stopped.
  - Avoid forcing `"move_completed": true` on existing deployments if already configured.
  - Update `delugevpn/config/auth` while `deluge` is stopped (not after `docker start`) and only append `$daemonun:$daemonpass:10` if the user entry is absent.
  - Warn if obsolete plaintext OpenVPN credential files remain in `delugevpn/config/openvpn/` or `sabnzbdvpn/config/openvpn/`.
- [ ] **P2-3: Bound Jackett/Homepage waits and fix `FlareSolverrUrl` update** (`mediabox.sh#L349-L362`)
  - Replace unbounded `while` loops for Jackett and Homepage with `wait_for_file` and clear timeout errors.
  - Fix Jackett `FlareSolverrUrl` replacement to handle both `null` (fresh install) and quoted string values without greedy regex matching.
- [ ] **P2-4: Audit host `$USER` vs `mediabox` (`PUID:PGID`) permissions** (`mediabox.sh#L198-L235`, `L342-L373`, `docker-compose.yml#L23`, `L153-L154`, `L261`, `L392`)
  - Check exit codes on post-launch file edits (`delugevpn/config`, `jackett/Jackett`, `homepage`) and handle/report permission errors when containers `chown` configs to `mediabox:mediabox`.
  - Create `${BOOKDIR}/Audio Books` in `mediabox.sh` (matching `docker-compose.yml`) so Docker does not auto-create it as `root:root`.
  - Verify whether `qmcgaw/gluetun` `chown`s `/gluetun/auth/config.toml` to `PUID:PGID` (which would block subsequent non-root runs of `ensure_gluetun_env` and `change_vpn.sh`).
  - Verify write permissions for direct user-mapped containers (`metube`, `kometa`) on `./metube` and `./plex-meta-manager`.

#### Phase 3: Homepage `HOMEPAGE_VAR_*` Secrets and 3-Way Merge

- **Commit scope:** `docker-compose.yml`, `mediabox.sh`, `lib/`, `tests/`, `prep/services.yaml`, `prep/settings.yaml`, `.gitignore`, `README.md`, `AGENTS.md`
- **Adversarial review:** Worth one (multi-service change spanning `docker-compose.yml`, `mediabox.sh`, `prep/`, and credential file)

- [ ] **P3-1: Fix `prep/settings.yaml` hostname placeholder** (`prep/settings.yaml#L5`, `mediabox.sh#L371`)
  - Change `title: thisishost Media Box` to `title: thishost Media Box`.
- [ ] **P3-2: Move Homepage widget secrets to `homepage/.env` (`HOMEPAGE_VAR_*`)** (`docker-compose.yml#L162-L176`, `prep/services.yaml`, `mediabox.sh#L368-L371`)
  - Add `env_file: ./homepage/.env` to `homepage` in `docker-compose.yml`.
  - Generate starter `homepage/.env` (`umask 077`, `chmod 600`, gitignored) if absent, with placeholder `HOMEPAGE_VAR_*` keys for Deluge, SABnzbd, Lidarr, Ombi, Radarr, Sonarr, Portainer, Tautulli, Plex, Jellyfin, and AudioBookShelf.
  - Reference `{{HOMEPAGE_VAR_*}}` in `prep/services.yaml` and remove unsafe `perl` interpolation of `$daemonpass`.
  - Ensure `homepage/.env` exists before `docker compose stop` and `docker compose up`.
  - Document in `README.md` that Homepage's Deluge widget expects the Deluge Web UI password (not necessarily the daemon RPC password).
- [ ] **P3-3: Implement tested 3-way merge for `homepage/*.yaml` with `.new` fallback** (`mediabox.sh#L362-L373`, `prep/`)
  - Write failing tests covering fresh install, clean 3-way merge, first upgrade without baseline, merge conflict fallback, and unchanged no-op.
  - Render `prep/{services,settings,docker,bookmarks}.yaml` with literal placeholder replacement (no regex/code interpolation).
  - Fresh install (target missing): write rendered file to `homepage/<file>` and save baseline in `homepage/.base/<file>`.
  - Upgrade with existing `homepage/.base/<file>`: run `git merge-file` on a temp copy; if exit `0`, atomically update `homepage/<file>` and refresh `homepage/.base/<file>`.
  - First upgrade (no `.base` yet) or merge conflict: leave live `homepage/<file>` untouched, write rendered output to `homepage/<file>.new` when different, and print `diff -u` instructions.
  - Update `README.md` and `AGENTS.md`.

#### Phase 4: Kometa `config.yml.template` Conversion

- **Commit scope:** `plex-meta-manager/config.yml.template`, `.gitignore`, `mediabox.sh`, `README.md`, `AGENTS.md`
- **Adversarial review:** Never

- [ ] **P4-1: Rename `plex-meta-manager/config.yml` to `config.yml.template`** (`plex-meta-manager/config.yml`, `.gitignore`)
  - `git mv plex-meta-manager/config.yml plex-meta-manager/config.yml.template`.
  - Add `plex-meta-manager/config.yml` to `.gitignore` so live tokens and Kometa Quickstart edits remain untracked.
- [ ] **P4-2: Initialise `plex-meta-manager/config.yml` safely in `mediabox.sh`** (`mediabox.sh`, `README.md`, `AGENTS.md`)
  - Copy `plex-meta-manager/config.yml.template` to `plex-meta-manager/config.yml` only when `config.yml` is missing.
  - Never overwrite an existing `plex-meta-manager/config.yml`.
  - Document the one-time server migration step in `README.md` and update `AGENTS.md`.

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

- [ ] **Set up Dagger CI (latest version, https://dagger.io/)**: Add a containerised Dagger CI pipeline running Python unit tests, test coverage, linters/formatters, static analysis (e.g. `ruff`, `mypy`/`pyright`, YAML & `docker compose config` validation), plus GitHub Actions (or local `dagger call`) integration. Check Dagger licence, maintenance status, and usage terms before introducing dependencies.
- [ ] **Reconcile download directory naming (`complete` vs `completed`)**: `*arr` services and `jackett` mount `${DLDIR}/complete` in `docker-compose.yml`, while `mediabox.sh` creates `completed` and `incomplete`. Decide whether to standardise with a non-destructive migration or document explicitly.
- [ ] **Audit unused `.env` / Compose fields**: `PMSTAG` is prompted and written to `.env` but `plex` in `docker-compose.yml` hardcodes `plexinc/pms-docker:latest`; `PWD` is written to `.env` as a legacy Minio carryover; `speedtest` hardcodes `DISPLAY_TIMEZONE="Australia/Adelaide"` instead of `${TZ}`.
- [ ] **Audit direct Docker socket mounts**: Review `glances` (`/var/run/docker.sock:ro`), `netdata` (`/var/run/docker.sock:rw`), `portainer`, and `wud` against `dockerproxy` where feasible.

---

## Completed

- [x] Replace archived binhex VPN images with Gluetun, Deluge, and SABnzbd (`37dc700`, `7b1e98a` on `main`).
