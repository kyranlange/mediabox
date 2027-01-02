# Mediabox Implementation Plan & Backlog

Running project backlog, decisions, and phased implementation roadmap for Mediabox across sessions.

---

## Research Findings & Constraints

- **Dozzle (`amir20/dozzle:latest`, `:8888`):** Has no web UI to create or change a login. Authentication only works with `DOZZLE_AUTH_PROVIDER=simple` and a bcrypt-hashed `/data/users.yml` (`./dozzle/users.yml`), and Dozzle fails to start if `simple` is enabled without `users.yml`. `mediabox.py` can hash passwords without host binaries by piping stdin (`docker run -i --rm amir20/dozzle:latest generate ...`, never `--password` in `argv`), storing `dozzle/users.yml` as `0640` group `mediabox` inside `2770` `./dozzle/`.
- **ntfy HTTPS & Web Push (`binwiederhier/ntfy:latest`, `:2586`):** Modern browsers block the Notification API and Service Workers on plain HTTP origins (anything except `https://` or `localhost`). Internal Docker publishers (`wud`, `*arr`, `beszel`, `backrest`, `uptime-kuma`) continue using `http://ntfy:8080`, while browser/mobile subscribers need HTTPS:
  - *Foreground browser alerts (tab open):* Work as soon as ntfy is opened over valid HTTPS (e.g., `sudo tailscale serve --bg --https=2586 http://<IP_ADDRESS>:2586`).
  - *Background Web Push (tab closed):* Requires an `https://` `NTFY_BASE_URL`, `NTFY_BEHIND_PROXY=true`, and VAPID keys (`NTFY_WEBPUSH_PUBLIC_KEY`, `NTFY_WEBPUSH_PRIVATE_KEY`, `NTFY_WEBPUSH_FILE=/var/cache/ntfy/webpush.db`, `NTFY_WEBPUSH_EMAIL_ADDRESS`) generated via `docker exec ntfy ntfy webpush keys`. Keep `NTFY_ADMIN_PASSWORD` out of `ntfy`'s `Config.Env` by placing Web Push settings in a separate `chmod 600` `ntfy/webpush.env` (or `0640` `ntfy/server.yml`) rather than mounting `ntfy/.env`.
- **Uptime Kuma v2 (`louislam/uptime-kuma:2-rootless`, `:3001`):** Has no CRUD REST API for monitors, notifications, or status pages (uses authenticated Socket.IO; direct SQLite edits are unsafe due to internal caching and encrypted fields). `uptime-kuma` joins only `mediabox`, so monitors use internal DNS for `mediabox` services (`http://ntfy:8080/v1/health`, `http://beszel:8090`, `http://radarr:7878`, `http://sonarr:8989`, `http://prowlarr:9696`, `http://bazarr:6767`, `http://cleanuparr:11011/health`, `http://seerr:5055/api/v1/settings/public`, `http://gluetun:8112`, `http://gluetun:8080`, `http://backrest:9898`, `http://syncthing:8384`, `http://dozzle:8080/healthcheck`) and host LAN IP `${IP_ADDRESS}` for `immich` (`:2283`) and `plex` (`:32400/identity`).
- **Beszel (`:8091`) & Backrest (`:9898`) → ntfy:** Both use Shoutrrr (`ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http`). Beszel stores webhooks in PocketBase's `user_settings` collection (accessible via PocketBase's HTTP JSON API after admin setup). Backrest attaches `actionShoutrrr` hooks per repository/plan inside `backrest/config/config.json` (only meaningful once repos/plans exist; avoid editing `config.json` while Backrest is running).
- **Bazarr (`:6767`):** `lib/discovery.py` already discovers `bazarr`, `sonarr`, and `radarr` API keys, and container media mounts match 1:1 (`/movies`, `/tv`, or `/data` with `MEDIAROOT`). Bazarr's REST API (`X-API-KEY` header, `POST /api/system/settings` `multipart/form-data`) can idempotently wire Sonarr/Radarr and create/assign an English language profile. Personal-account subtitle providers (e.g., OpenSubtitles.com, Subdl) stay manual.
- **Prowlarr (`:9696`) + FlareSolverr (`:8191`) & Gluetun VPN Proxy (`gluetun:8118`):** `lib/discovery.py` already discovers Prowlarr's API key from `prowlarr/config.xml`, and `prowlarr`, `flaresolverr`, and `gluetun` share the `mediabox` network. Prowlarr's v1 REST API (`GET/POST /api/v1/tag`, `GET /api/v1/indexerproxy/schema`, `GET/POST /api/v1/indexerproxy`) can idempotently register both the `FlareSolverr` proxy (`http://flaresolverr:8191`, tag `flaresolverr`) and an `Http` indexer proxy pointing at Gluetun's authenticated HTTP proxy (`gluetun:8118`, using `HTTPPROXY_USER`/`HTTPPROXY_PASSWORD` from `gluetun/.env`, tag `vpn`) without routing local `*arr` sync traffic through the VPN or breaking private trackers that disallow VPN IPs. Note: Prowlarr applies one indexer proxy per indexer, and FlareSolverr fetches pages from its own container unless configured separately.
- **Cleanuparr (`:11011`):** Enforces a mandatory first-run admin login (with optional 2FA) before its `X-Api-Key` REST API (`/api/configuration/*`, `/api/v2/stats`) is usable. Because `deluge` and `sabnzbd` share `gluetun`'s network namespace, Cleanuparr must point at `http://gluetun:8112` (Deluge) and `http://gluetun:8080` (SABnzbd) rather than `deluge`/`sabnzbd`.

---

## Phased Roadmap

### Phase 1: Dozzle Authentication & Hardening *(Do First)*

- **Goal:** Make Dozzle usable with login protection out of the box, matching Mediabox's non-root and secret-handling invariants.
- **Adversarial review:** Always required (credential handling, `dozzle/users.yml` permissions, `docker-compose.yml`, `mediabox.py`, `lib/doctor.py`).

- [x] **P1-1: Add Dozzle `simple` auth provisioning and hardening** (`docker-compose.yml`, `lib/dozzle.py`, `lib/prompts.py`, `lib/storage.py`, `lib/doctor.py`, `mediabox.py`, `prep/services.yaml`, `README.md`, `architecture.md`, `AGENTS.md`, `tests/`)
  - Enabled `DOZZLE_AUTH_PROVIDER=simple`, `DOZZLE_AUTH_TTL=168h`, and native `healthcheck: ["CMD", "/dozzle", "healthcheck"]` in `docker-compose.yml`, plus `/healthcheck` ping in `prep/services.yaml`.
  - Added interactive username/password prompt (zero plaintext on disk; bcrypt hash only in `dozzle/users.yml`) during `./mediabox.sh` before stopping containers when missing, plus standalone `./mediabox.sh --set-dozzle-login` to rotate credentials and recreate only `dozzle`.
  - Password is piped via stdin to `docker run --rm -i amir20/dozzle:latest generate` (never in `argv`), `./dozzle` is tightened to `2770`, `dozzle/users.yml` is written `0640` group `mediabox` (aborting instead of widening permissions), and `lib/doctor.py` audits `dozzle/users.yml`, `dozzle/users.yaml`, and `dozzle/`.

### Phase 2: ntfy HTTPS & Web Push Notifications

- **Goal:** Eliminate the ntfy WebUI HTTPS warning and enable desktop/mobile push notifications before wiring remaining alert consumers.
- **Adversarial review:** Always required (new secret file / VAPID private key handling, `docker-compose.yml`, `lib/doctor.py`).

- [ ] **P2-1: Support HTTPS `NTFY_BASE_URL`, `NTFY_BEHIND_PROXY`, and VAPID Web Push keys** (`docker-compose.yml`, `lib/env.py`, `lib/notify.py`, `lib/provision.py`, `lib/doctor.py`, `README.md`, `architecture.md`, `AGENTS.md`, `tests/`)
  - Keep internal container publishing on `http://ntfy:8080` while allowing an optional `https://` external base URL (e.g., Tailscale Serve `https://<host>.<tailnet>.ts.net:2586`).
  - When an `https://` base URL is configured, enable `NTFY_BEHIND_PROXY=true`, generate VAPID keys via `docker exec ntfy ntfy webpush keys`, and store them in a dedicated `chmod 600` `ntfy/webpush.env` (never mounting `ntfy/.env` so `NTFY_ADMIN_PASSWORD` stays out of `Config.Env`).
  - Document exact `tailscale serve` setup and browser subscription verification steps in `README.md` (and verify with a test notification end-to-end).
  - *Open choice to confirm:* Tailscale Serve HTTPS (recommended, zero new containers, matches prior stack decision) vs. adding a local LAN reverse proxy (e.g., Caddy + domain/DNS-01).

### Phase 3: Monitoring & Alerting Setup (Uptime Kuma, Beszel, Backrest → ntfy)

- **Goal:** Complete day-one setup of Uptime Kuma and route alerts from Beszel, Backrest, and Uptime Kuma into `ntfy`.
- **Adversarial review:** Worth one if adding Beszel/Backrest API or config provisioning helpers (credential handling → always if storing or prompting passwords); never if docs-only.

- [ ] **P3-1: Wire Beszel & Backrest alerts to `ntfy`** (`lib/beszel.py` or `lib/notify.py`, `lib/provision.py`, `README.md`, `tests/`)
  - **Beszel:** Optionally automate local system (`/beszel_socket/beszel.sock`) registration and `ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http` webhook wiring via PocketBase's HTTP API once the admin account exists (or provide a non-disruptive helper/runbook).
  - **Backrest:** Document and verify `actionShoutrrr` hook configuration (`ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http`, `CONDITION_ANY_ERROR` + optional `CONDITION_SNAPSHOT_SUCCESS`) per repository/plan, and test alert delivery.
- [ ] **P3-2: Configure Uptime Kuma monitors, `ntfy` provider, and Homepage status widget** (`README.md`, `prep/services.yaml`, optional helper)
  - Configure the `ntfy` notification provider (`http://ntfy:8080`, Access Token `NTFY_TOKEN`, topic `NTFY_TOPIC`) as default for new monitors.
  - Add curated Mediabox monitors using internal `mediabox` DNS for stack services and `${IP_ADDRESS}` for `immich` (`:2283`) and `plex` (`:32400/identity`).
  - Create a `mediabox` Status Page and wire `HOMEPAGE_VAR_UPTIME_KUMA_SLUG=mediabox` in `homepage/.env` so the Homepage Uptime Kuma widget goes live.
  - *Open choice to confirm:* Guided UI checklist (zero extra tooling/containers for a one-time setup) vs. scripting Uptime Kuma v2 via an ephemeral third-party Socket.IO/CLI container (requires licence/maintenance review).

### Phase 4: Media Stack Automation (Bazarr & Prowlarr Proxies)

- **Goal:** Automate Bazarr English subtitles and Prowlarr's FlareSolverr + Gluetun VPN indexer proxies using already-discovered API keys.
- **Adversarial review:** Always required (Prowlarr VPN proxy reads `HTTPPROXY_PASSWORD` from `gluetun/.env`, plus new API provisioning modules touching `lib/provision.py` and `*arr`/Prowlarr keys).

- [x] **P4-1: Idempotently provision Bazarr Sonarr/Radarr links and English language profile** (`lib/bazarr.py`, `lib/provision.py`, `README.md`, `architecture.md`, `tests/`)
  - Reuses API keys discovered by `lib/discovery.py` (`bazarr`, `sonarr`, `radarr`, with `homepage/.env` fallback).
  - Idempotently enables `sonarr:8989` and `radarr:7878` (skipping existing or user-disabled connections), enables English (`en`), creates an `English` profile accepting standard/HI English plus forced English for foreign-dialogue scenes when none exist, enables free no-account providers (`embeddedsubtitles`, `podnapisi`, `yifysubtitles`, `tvsubtitles`) when empty, and triggers `update_series`/`update_movies` for newly linked apps.
- [x] **P4-2: Idempotently register FlareSolverr indexer proxy in Prowlarr** (`lib/prowlarr.py`, `lib/provision.py`, `README.md`, `architecture.md`, `tests/`)
  - Ensures tag `flaresolverr` exists (`/api/v1/tag`) and registers `FlareSolverr` at `http://flaresolverr:8191/` via `/api/v1/indexerproxy` (skipping if any `FlareSolverr` proxy already exists).
- [x] **P4-3: Idempotently register Gluetun VPN HTTP proxy in Prowlarr** (`lib/prowlarr.py`, `lib/provision.py`, `README.md`, `architecture.md`, `tests/`)
  - Reads `HTTPPROXY_USER`/`HTTPPROXY_PASSWORD` from regular non-symlink `gluetun/.env` (redacted on errors), ensures tag `vpn`, and registers a tag-scoped `Http` proxy targeting `gluetun:8118` (skipping if already present).
- [x] **P4-4: Wire `*arr` fullSync apps and opt-in `PROWLARR_INDEXERS` in Prowlarr** (`lib/prowlarr.py`, `lib/provision.py`, `README.md`, `architecture.md`, `tests/`)
  - Idempotently connects `Sonarr`, `Radarr`, and `Lidarr` (`fullSync` via `/api/v1/applications`) so Prowlarr pushes indexers directly into `*arr`.
  - Reads optional gitignored `PROWLARR_INDEXERS` (plus optional `PROWLARR_INDEXER_TAG`) from `.env` to seed user-selected definition names via `/api/v1/indexer/schema` without hardcoding specific sites in Git.

### Phase 5: Cleanuparr Queue & Download Hygiene Setup

- **Goal:** Configure Cleanuparr safely against Mediabox's `*arr` apps and VPN-routed download clients without prematurely killing valid downloads.
- **Adversarial review:** Worth one if adding API automation; never if docs/runbook only.

- [ ] **P5-1: Configure Cleanuparr connections, malware blocklist, and queue-cleaner rules** (`README.md`, `architecture.md`, optional `lib/cleanuparr.py` + `prep/services.yaml`)
  - Complete mandatory first-run admin login at `http://<IP_ADDRESS>:11011` and generate an API key if opting into automation or a Homepage stats widget (`/api/v2/stats`).
  - Connect Sonarr (`http://sonarr:8989`), Radarr (`http://radarr:7878`), Lidarr (`http://lidarr:8686`), Deluge (`http://gluetun:8112`), and SABnzbd (`http://gluetun:8080`).
  - Enable malware/content blocklist (`*.lnk`, `*.zipx`, executables) and conservative queue-cleaner strike rules (e.g., 3 strikes before remove + blocklist + re-search), plus optional `ntfy` strike notifications.
  - *Open choice to confirm:* Guided setup runbook in `README.md` vs. post-login API provisioning script once Cleanuparr's admin login & API key exist.
