# Mediabox Architecture & Technical Reference

Technical details, Compose overlays, permission invariants, and override knobs for Mediabox services. For installation and day-one usage, see [README.md](README.md).

## Immich

### Containers, Permissions, and Upgrades

- **Topology:** `immich-server`, `immich-machine-learning`, `immich-postgres`, and `immich-redis` share the dedicated `immich` bridge network (`immich-postgres` and `immich-redis` publish no host ports).
- **Users & permissions:** `immich-server`, `immich-machine-learning`, and `immich-redis` run as `user: "${PUID}:${PGID}"` (`mediabox`) with `no-new-privileges:true`. `mediabox.py` applies group-writable (`2775`) permissions to `${PHOTODIR}`, `immich/cache`, and `immich/model-cache` when the operator belongs to group `mediabox`. `immich-postgres` keeps its upstream entrypoint (UID `999`, mode `0700` on `immich/postgres/`) for `initdb` compatibility and database isolation; generated database credentials live in `immich/.env` (`chmod 600`).
- **WUD exclusion:** All four Immich containers set `wud.trigger.exclude=dockercompose.local` so server and ML stay version-matched (`${IMMICH_VERSION:-v4}`) and PostgreSQL/VectorChord never undergo unplanned major upgrades.

### Storage Layout and Template

- `docker-compose.yml` enables Immich's storage template via `IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED=${IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED:-true}` and `IMMICH_CONFIG_STORAGE_TEMPLATE_TEMPLATE={{y}}/{{MM}}/{{filename}}`, organizing managed uploads under `${PHOTODIR}/library/<storage_label>/YYYY/MM/<filename>`.
- Those two fields are locked read-only in Immich's UI while set via environment variables:
  - Set `IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED=false` in `.env` to disable.
  - Override `IMMICH_CONFIG_STORAGE_TEMPLATE_TEMPLATE` in `docker-compose.override.yml` if you want a different pattern.
  - Run Immich's **Storage Template Migration** job under **Administration → Jobs** to reorganize pre-existing uploads out of `${PHOTODIR}/upload/` or after changing an existing user's storage label.
- When `PHOTODIR` changes on an already-initialized database, `mediabox.py` migrates Immich's six system folders (`backups`, `encoded-video`, `library`, `profile`, `thumbs`, `upload`) before overwriting `.env` or starting containers.

### Admin, Storage Label, and API Key Provisioning

- When `HOMEPAGE_VAR_IMMICH_API_KEY` is blank in `homepage/.env`, `mediabox.py` prompts post-launch to create the initial admin or sign in as an existing admin, mints a `server.statistics`-only API key into `homepage/.env`, revokes the temporary login session, and recreates Homepage without storing the password.
- Immich's `POST /api/auth/admin-sign-up` assigns `storageLabel: "admin"` by default. On fresh sign-up, `mediabox.py` replaces `"admin"` with the label entered during setup; on upgrades and `--import-immich`, existing labels are preserved (change an existing user's label under **Administration → Users → Edit**).

### External Photo Library

- Setting `IMMICH_EXTERNAL_PHOTODIR` activates `docker-compose.immich-external.yml` via `COMPOSE_FILE` in `.env`, mounting `${IMMICH_EXTERNAL_PHOTODIR}:/external-photos:rw` into `immich-server`. Read-write access lets Immich delete external originals (after Immich Trash is emptied) and write XMP sidecars; `mediabox.py` warns with a `chgrp`/`chmod`/`g+s` command if `mediabox` lacks write access.
- Before stopping containers, `mediabox.py` verifies `IMMICH_EXTERNAL_PHOTODIR` is an existing real directory (not a symlink) disjoint from `PHOTODIR` and the Mediabox repository.
- On initial enablement, `mediabox.py` idempotently registers `/external-photos` via `POST /api/libraries` with default exclusion patterns (`**/.private/**`, `**/.*/**`, `**/.stfolder/**`, `**/.stversions/**`, `**/.dtrash/**`, `**/@eaDir/**`, `**/._*`) and triggers an initial scan (`POST /api/libraries/{id}/scan`). Override the patterns in `.env` with comma-separated `IMMICH_EXTERNAL_EXCLUSIONS=...` (or `IMMICH_EXTERNAL_EXCLUSIONS=` to clear defaults).
- Extra external mounts can be added in `docker-compose.override.yml`; re-run `./mediabox.sh` (or append `:docker-compose.override.yml` to `COMPOSE_FILE` in `.env`) so Docker Compose loads the override whenever `COMPOSE_FILE` is set.
- Enter `none` at the `IMMICH_EXTERNAL_PHOTODIR` prompt on an upgrade to disable the mount, then remove the unused library under **Administration → External Libraries**.

### Importing Existing Photos (`immich-cli`)

- Upfront import setup in `./mediabox.sh` and standalone `./mediabox.sh --import-immich [PATH]` validate that the source directory does not overlap `PHOTODIR`, `IMMICH_EXTERNAL_PHOTODIR`, or the Mediabox repository.
- Uploads run in an ephemeral non-root `ghcr.io/immich-app/immich-cli:latest` container as the operator's UID/GID with `/import:ro` and a temporary `chmod 600` `auth.yml` mounted via `IMMICH_CONFIG_DIR` (keeping `IMMICH_API_KEY` out of Docker `Config.Env`). The temporary upload API key, config directory, and login session are removed in `finally`.

### Hardware Video Transcoding (VAAPI)

- When `/dev/dri/renderD*` and the host `render`/`video` groups exist, `mediabox.py` adds `docker-compose.vaapi.yml` to `COMPOSE_FILE` in `.env` (preserving custom `COMPOSE_FILE` entries and keeping `docker-compose.override.yml` last), mounting `/dev/dri` with `RENDERGRP`/`VIDEOGRP` into both `immich-server` and `plex` and enabling `IMMICH_CONFIG_FFMPEG_ACCEL=vaapi` and `IMMICH_CONFIG_FFMPEG_ACCEL_DECODE=true`.
- For Plex hardware transcoding, enable **Use hardware acceleration when available** under **Settings → Transcoder** (requires Plex Pass).
- On hosts without a render node, `mediabox.py` omits `docker-compose.vaapi.yml` (omitting `COMPOSE_FILE` when no other overlay or custom file is active) and falls back to CPU transcoding.
- On hosts whose render node lacks VAAPI support (for example NVIDIA), set `IMMICH_CONFIG_FFMPEG_ACCEL=disabled` and `IMMICH_CONFIG_FFMPEG_ACCEL_DECODE=false` in `.env`.

## Syncthing

- **Container & permissions:** Runs official `syncthing/syncthing:latest` as `user: "${PUID}:${PGID}"` (`mediabox`) with `no-new-privileges:true`, `UMASK=002`, and `STHOMEDIR=/var/syncthing/config`. Config and state live under `./syncthing/` (gitignored; `mediabox.py` pre-creates `syncthing/config` and tightens it to group-writable mode `2770`, stripping world access). Excluded from WUD auto-recreate (`wud.trigger.exclude=dockercompose.local`) so WUD does not recreate `syncthing` from `docker-compose.yml` alone and drop `docker-compose.immich-external.yml`'s `/data/photos:rw` mount.
- **Network binding & GUI auth:** Web UI (`8384/tcp`) and sync listeners (`22000/tcp`, `22000/udp`) bind to `${IP_ADDRESS}` rather than `0.0.0.0`. Because bridge mode with `${IP_ADDRESS}` binding does not forward LAN UDP broadcasts (`21027/udp`), configure LAN peers with static addresses (`dynamic, tcp://<IP_ADDRESS>:22000, quic://<IP_ADDRESS>:22000`) to avoid falling back to external relays. Post-launch, when Syncthing's Web UI has no login configured yet, `mediabox.py` prompts to set a username and password via `PATCH /rest/config/gui` (Syncthing hashes the password with bcrypt into `syncthing/config/config.xml` without storing plaintext credentials on disk).
- **Mounts & automatic folder provisioning:**
  - `${PHOTODIR}/library:/data/immich-library:ro` — read-only bind mount enforcing Send-Only mirroring of Immich's managed library (`mediabox.py` pre-creates `${PHOTODIR}/library` so Docker never creates it as `root:root`). Post-launch (before `PATCH /rest/config/gui` reloads the listener), `mediabox.py` idempotently registers folder ID `immich-library` (`/data/immich-library`, `sendonly`, `markerName: ".immich"`) via `POST /rest/config/folders` using Syncthing's `/rest/config/defaults/folder` schema. Setting `markerName` to `.immich` lets Syncthing validate the read-only mount against Immich's existing marker (in the Web UI this lives under **Actions → Advanced → Folders → `<folder>` → Marker Name**).
  - `${IMMICH_EXTERNAL_PHOTODIR}:/data/photos:rw` — enabled automatically via `docker-compose.immich-external.yml` whenever `IMMICH_EXTERNAL_PHOTODIR` is set. Post-launch, `mediabox.py` seeds a default `.stignore` (without overwriting user edits and refusing symlinks) and idempotently registers folder ID `external-photos` (`/data/photos`, `sendreceive`, 90-day staggered versioning).
- **Linux client helper (`setup_syncthing_client.py`):** Stdlib-only non-root helper for Linux desktops/laptops (run from a Mediabox checkout so `lib/` is available). It never installs packages and never requests NAS API keys; it restricts `--gui-url` to loopback hosts (pinning local `https-cert.pem` when using `https://`), creates `.stignore` before enabling `systemctl --user enable --now syncthing.service`, reads the local Syncthing API key using Syncthing's `STHOMEDIR`/`STCONFDIR`+`STDATADIR`/XDG config-before-state precedence, rejects self-pairing, registers the NAS device with `dynamic` + `tcp://<NAS>:22000` + `quic://<NAS>:22000`, and adds `external-photos` (`sendreceive`, 90-day staggered) and `immich-library` (`receiveonly`, 90-day staggered) with optional `--photos-folder-id`/`--immich-folder-id` overrides and explicit blank `encryptionPassword`.
- **Homepage widget:** `lib/discovery.py` auto-discovers `<gui><apikey>` from `syncthing/config/config.xml` into `HOMEPAGE_VAR_SYNCTHING_API_KEY` in `homepage/.env`.

## Docker Socket Proxy & Non-Root Hardening

- **Internal `dockerproxy` network:** `dockerproxy` joins only the `internal: true` `dockerproxy` bridge network with no published host ports, preventing LAN hosts from querying `/containers/{id}/json` and reading `Config.Env` secrets. `homepage` (via `prep/docker.yaml`'s `host: dockerproxy`) and `glances` (via `DOCKER_HOST=tcp://dockerproxy:2375`) join both `mediabox` and `dockerproxy` to read container metadata/stats without mounting `/var/run/docker.sock`.
- **Non-root AudioBookShelf & `no-new-privileges`:** `audiobookshelf` runs as `user: "${PUID}:${PGID}"` (`mediabox`) with `no-new-privileges:true`. `mediabox.py` pre-applies group-writable permissions on `audiobookshelf/` and `audiobookshelf/metadata/`, and recursively checks `audiobookshelf/` (via `lib.migrate.check_tree_writable_by_ids`) to detect legacy root-owned files (such as `absdatabase.sqlite`) on upgrades. `dockerproxy`, `flaresolverr`, `kometa`, and `metube` also set `no-new-privileges:true`.

## Networking, Log Rotation & Memory Limits

- **Compose networks:** Standard bridge services share the dedicated `mediabox` bridge network for container-name DNS and isolation from Docker's legacy default bridge. `dockerproxy` stays isolated on internal `dockerproxy`, Immich's four services stay on `immich`, `plex` keeps `network_mode: host` for DLNA/GDM LAN discovery, and `deluge`/`sabnzbd`/`speedtest-vpn` share `gluetun`'s network namespace (`service:gluetun`).
- **Log rotation:** `docker-compose.yml` applies a shared `x-logging` anchor (`json-file`, `max-size: "10m"`, `max-file: "3"`) to every service, capping container logs at 30 MB per service.
- **Memory limit knobs:** `immich-machine-learning` (`IMMICH_ML_MEM_LIMIT`) and `plex` (`PLEX_MEM_LIMIT`) accept optional RAM limits in `.env` (default `0`, unlimited, preserved across upgrades by `mediabox.py`). On memory-constrained hosts, start with `IMMICH_ML_MEM_LIMIT=4g` (raise to `6g` for larger CLIP models) and `PLEX_MEM_LIMIT=4g`; Docker OOM-kills a container that exceeds `mem_limit`.

## Downloads & Unified Media Layout (Hardlinks)

- **Default per-category layout:** `docker-compose.yml` mounts `${DLDIR}:/data` in `deluge`/`sabnzbd`, `${DLDIR}/complete:/data/complete` in `*arr`, `${DLDIR}/complete:/downloads` in `jackett`, and `${DLDIR}/complete/books:/downloads` in `lazylibrarian`. `mediabox.py` pre-creates `${DLDIR}/complete`, `${DLDIR}/complete/books`, and `${DLDIR}/incomplete` (never removing a legacy `${DLDIR}/completed` directory on upgrades) and checks `mediabox` write access on all three. Fresh Deluge installs default `move_completed_path` to `/data/complete` (or `/data/torrents` when `MEDIAROOT` is set); upgrades preserve existing `core.conf` paths.
- **Opt-in unified `/data` overlay (`MEDIAROOT`):** Because separate Docker mounts (`/data/complete` vs `/movies` or `/tv`) prevent Linux hardlinks and atomic moves, setting `MEDIAROOT` in `./mediabox.sh` (or `.env`) activates `docker-compose.unified-media.yml` via `COMPOSE_FILE`. `mediabox.py` validates that `MEDIAROOT` is an absolute non-symlink directory disjoint from the repository, `PHOTODIR`, and `IMMICH_EXTERNAL_PHOTODIR`, pre-creates TRaSH Guides subfolders (`torrents`, `usenet/complete`, `usenet/incomplete`, `media/{movies,tv,music,books}`), checks `mediabox` write access across all of them, and mounts `${MEDIAROOT}:/data` into `deluge`, `sabnzbd`, `jackett`, `lazylibrarian`, `lidarr`, `radarr`, `sonarr`, and `plex`.
- **Using the unified layout:** Because Docker Compose merges volumes by target path, `${MEDIAROOT}:/data` **replaces** base `docker-compose.yml`'s `${DLDIR}:/data` mount in `deluge` and `sabnzbd` immediately — stop downloaders and move active/seeding downloads into `${MEDIAROOT}/torrents` or `${MEDIAROOT}/usenet` before enabling `MEDIAROOT` on an existing deployment. Point Deluge to `/data/torrents`, SABnzbd to `/data/usenet/incomplete` and `/data/usenet/complete`, `*arr` root folders to `/data/media/{movies,tv,music,books}`, and Plex libraries to `/data/media/{movies,tv,music}`. Base `docker-compose.yml`'s legacy `/data/complete` (`*arr`) and `/data/{tvshows,movies,music}` (`plex`) remain overmounted as nested child mounts (Docker may create empty mountpoint stub directories for them inside `${MEDIAROOT}`), while `/data/torrents`, `/data/usenet`, and `/data/media` stay on the unified `/data` mount. Enter `none` at the `MEDIAROOT` prompt to disable the overlay.
