# Mediabox

Mediabox is a Docker Compose media aggregator stack. For technical internals, environment variables, and Compose overlays, see [architecture.md](architecture.md).

Components include:

*   [AudioBookShelf](https://www.audiobookshelf.org)
*   [Backrest Restic Web UI](https://garethgeorge.github.io/backrest/)
*   [Bazarr subtitle manager](https://www.bazarr.media/)
*   [Beszel system & container monitoring](https://beszel.dev/)
*   [Cleanuparr queue & download hygiene](https://github.com/Cleanuparr/Cleanuparr)
*   [Deluge torrent client (routed via Gluetun VPN)](http://deluge-torrent.org/)
*   [Docker Socket Proxy](https://github.com/Tecnativa/docker-socket-proxy)
*   [Dozzle live container log viewer](https://dozzle.dev/)
*   [Flaresolverr proxy server to bypass Cloudflare protection (used with Prowlarr / Jackett)](https://github.com/FlareSolverr/FlareSolverr)
*   [Glances system monitoring](https://nicolargo.github.io/glances/)
*   [Gluetun VPN client gateway](https://github.com/qdm12/gluetun)
*   [Homepage - Server Dashboard](https://github.com/benphelps/homepage)
*   [Immich Photo and Video Library](https://immich.app/)
*   [Jackett Tracker API and Proxy](https://github.com/Jackett/Jackett)
*   [Jellyfin Free Software Media System](https://github.com/jellyfin/jellyfin) (optional, commented out in `docker-compose.yml` by default)
*   [Kometa](https://kometa.wiki/)
*   [Kometa Quickstart](https://kometa.wiki/en/latest/kometa/scripts/quickstart/)
*   [LazyLibrarian Book collection manager](https://lazylibrarian.gitlab.io/)
*   [Lidarr Music collection manager](https://lidarr.audio/)
*   [MeTube Web GUI for youtube-dl](https://github.com/alexta69/metube)
*   [ntfy push notifications](https://ntfy.sh/)
*   [Plex media server](https://www.plex.tv/)
*   [Portainer Docker Container manager](https://portainer.io/)
*   [Prowlarr indexer manager](https://prowlarr.com/)
*   [Radarr movie library manager](https://radarr.video/)
*   [Recyclarr TRaSH Guides profile sync](https://recyclarr.dev/)
*   [SABnzbd Usenet download tool (routed via Gluetun VPN)](https://github.com/sabnzbd/sabnzbd)
*   [Seerr media request manager](https://seerr.dev/)
*   [Sonarr TV library manager](https://sonarr.tv/)
*   [Speedtest Tracker](https://github.com/alexjustesen/speedtest-tracker) (direct and Gluetun VPN history)
*   [Syncthing](https://syncthing.net/) (continuous file synchronization)
*   [Tautulli Plex Media Server monitor](https://github.com/tautulli/tautulli)
*   [Uptime Kuma service uptime monitoring](https://github.com/louislam/uptime-kuma)
*   [WUD - What's Up Docker](https://getwud.app/)

## Prerequisites

*   [Ubuntu Server 24.04+](https://ubuntu.com/download/server) (includes Python 3.12+, stdlib only)
*   [Private Internet Access](https://www.privateinternetaccess.com/) account (see the [Gluetun wiki](https://github.com/qdm12/gluetun-wiki) for other providers)
*   Git, `curl`, OpenSSL, and `openssh-client` (`ssh-keygen` derives Beszel's agent key)
*   [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) and the [Docker Compose plugin](https://docs.docker.com/compose/install/linux/)

`mediabox.py` requires the `docker compose` v2 plugin and does not install or update Docker; Gluetun requires `/dev/net/tun` (enabled by default on Ubuntu Server).

Follow Docker's official guides above to install Docker Engine and the Compose plugin (resolving any conflicting packages as documented), then install the host utilities and verify Compose:

```bash
sudo apt update
sudo apt install curl git openssl openssh-client python3
docker compose version
```

## Using Mediabox

1.  Create the `mediabox` system account used as the container UID/GID:

    ```bash
    sudo adduser --no-create-home --shell /bin/false --group --system mediabox
    ```

2.  Add `mediabox` to `docker`, and add your operator account to both `docker` and `mediabox`, then log out and back in so the group change takes effect (note that membership in `docker` grants root-equivalent host access):

    ```bash
    sudo usermod -aG docker mediabox
    sudo usermod -aG docker,mediabox "$USER"
    ```

3.  Clone the repository and move it to `/opt`:

    ```bash
    git clone https://github.com/kyranlange/mediabox.git
    sudo mv mediabox /opt/
    cd /opt/mediabox/
    ```

4.  Run `./mediabox.sh` (or `./mediabox.py`) as your non-root account. Do not use `sudo`; `mediabox.py` exits if run as root.

5.  Open Homepage at `http://<IP_ADDRESS>` (or `http://<hostname>`), then work through [Day One Setup](#day-one-setup) for any services you want to finish configuring.

### Setup prompts

On first setup, `mediabox.py` asks for:

1.  Your Private Internet Access username, password, and a region supporting port forwarding.
2.  An optional Plex Claim Token from [plex.tv/claim](https://www.plex.tv/claim).
3.  Folders for downloads, TV, miscellaneous files, movies, music, books, podcasts, and Immich's managed photo library (kept separate from existing photo archives), plus optional folders for an existing external photo library (shared by Immich and Syncthing), a unified media root for hardlinks and atomic moves, and existing Restic backup repositories. Press Tab to autocomplete, `?` to browse, or Enter for defaults/skip.
4.  A username and password for the Deluge daemon.
5.  A username and password for Dozzle's Web UI (hashed via stdin into `dozzle/users.yml`; skipped once created).
6.  Optional Kometa API tokens (press Enter to skip and configure later via Kometa Quickstart).
7.  Whether to copy an existing photo folder into Immich after startup.

Once setup completes, `mediabox.py` starts the stack. See [architecture.md](architecture.md) for `.env` variables and Compose overlay details.

### CLI options

`./mediabox.sh` and `./mediabox.py` accept the same flags (pass `--help` for full usage). Standalone flags are mutually exclusive and never run as root:

| Command | Effect | Stops stack? |
| --- | --- | --- |
| `./mediabox.sh` | Interactive first-time setup or non-destructive upgrade | Yes (on upgrade) |
| `./mediabox.sh --doctor` | Read-only audit of secret modes, mount writability, Gluetun health + forwarded port, WUD overlay safety, disk space, and stale legacy items | No |
| `./mediabox.sh --sync-homepage` | 3-way merge `prep/*.yaml` into `homepage/` and restart only `homepage` | No |
| `./mediabox.sh --discover-keys` | Backfill blank `homepage/.env`, Kometa, and Recyclarr keys from running services (excluding Immich), mint/rotate blank Speedtest tokens, recreate `homepage` if `homepage/.env` changed, and restart `kometa` if Kometa tokens changed | No |
| `./mediabox.sh --set-dozzle-login` | Set or rotate Dozzle's Web UI login (`dozzle/users.yml`), invalidate existing sessions (`dozzle/session_secret`), and recreate only `dozzle` | No |
| `./mediabox.sh --import-immich [PATH]` | Import an existing photo folder into Immich via ephemeral `immich-cli` | No |

## Day One Setup

Keep all dashboards on a trusted LAN unless proxied via [Tailscale](#remote-access--sharing-services-tailscale).

### First-login services

- **Portainer** (`http://<IP_ADDRESS>:9000`): set an admin password on first login.
- **Beszel** (`http://<IP_ADDRESS>:8091`): create an admin account, click **Add System**, and enter `/beszel_socket/beszel.sock` as **Host / IP**.
- **Uptime Kuma** (`http://<IP_ADDRESS>:3001`), **Backrest** (`http://<IP_ADDRESS>:9898`), **Seerr** (`http://<IP_ADDRESS>:5055`), **Bazarr** (`http://<IP_ADDRESS>:6767`), **Cleanuparr** (`http://<IP_ADDRESS>:11011`): open on your LAN to complete initial setup/login.
- **Dozzle** (`http://<IP_ADDRESS>:8888`, live container logs): sign in with the username and password set during `./mediabox.sh` (sessions stay active for 7 days; rotate anytime with `./mediabox.sh --set-dozzle-login`, which also invalidates existing sessions).
- **Glances** (`http://<IP_ADDRESS>:61208`): works immediately with no setup.

### Homepage

`mediabox.py` creates `homepage/.env` (`chmod 600`) and auto-fills API keys for Radarr, Sonarr, Lidarr, Bazarr, Prowlarr, Seerr, SABnzbd, Tautulli, Plex, Syncthing, Immich, and both Speedtest Trackers without overwriting existing values. Run `./mediabox.sh --discover-keys` anytime to backfill blanks for those services except Immich without stopping the rest of the stack (it mints/rotates blank Speedtest tokens, recreates `homepage` if `homepage/.env` changes, and restarts `kometa` if Kometa tokens change).

Optional manual keys in `homepage/.env` (apply with `docker compose up -d --force-recreate homepage`):

- `HOMEPAGE_VAR_DELUGE_PASSWORD`: Deluge **Web UI** password (distinct from its daemon RPC password).
- `HOMEPAGE_VAR_WUD_API_KEY`: read-only Personal API Token from WUD (**My Profile → Personal API Tokens**).
- `HOMEPAGE_VAR_BESZEL_USERNAME` / `HOMEPAGE_VAR_BESZEL_PASSWORD`: Beszel admin email and password.
- `HOMEPAGE_VAR_UPTIME_KUMA_SLUG`: slug of a Status Page created in Uptime Kuma.

If setup warns that a Speedtest token could not be created, mint a **Read Results** token at `http://<IP_ADDRESS>:8765/admin/api-tokens` (direct) or `http://<IP_ADDRESS>:8766/admin/api-tokens` (VPN) and save it to `HOMEPAGE_VAR_SPEEDTEST_API_KEY` or `HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY`. If your router blocks DNS rebinding, allow `plex.direct` so containers can resolve Plex over TLS. See the [Homepage widget docs](https://gethomepage.dev/widgets/) for details.

### VPN (Gluetun)

All `deluge` and `sabnzbd` traffic routes through Gluetun's PIA WireGuard tunnel, so downloads stop rather than leaking if the VPN drops.

- **Speed comparison**: direct (`http://<IP_ADDRESS>:8765`, hourly at `:00`) and VPN (`http://<IP_ADDRESS>:8766`, hourly at `:30`) Speedtest Trackers measure general throughput, not specific Usenet servers.
- **Port forwarding**: Gluetun requests a PIA forwarded port and syncs it into `deluge` automatically.
- **HTTP proxy**: authenticated VPN proxy at `http://<IP_ADDRESS>:8118` (credentials in `gluetun/.env`).
- **Changing regions or refreshing WireGuard**: run `./change_vpn.sh` interactively, `--refresh` to re-register the current region, or `--if-unhealthy` to refresh only when `gluetun` is unhealthy. To recover automatically from evicted peers, add to `crontab -e` as the non-root operator:

  ```cron
  */15 * * * * flock -n /tmp/mediabox-vpn-refresh.lock /opt/mediabox/change_vpn.sh --if-unhealthy
  ```

- **Updating or restarting Gluetun**: because `deluge`, `sabnzbd`, and `speedtest-vpn` share Gluetun's network namespace, recreate all four together:

  ```bash
  docker compose pull gluetun && docker compose up -d --force-recreate gluetun deluge sabnzbd speedtest-vpn
  ```

### WUD

WUD checks images every six hours and auto-updates most Compose services (backing up changes to `docker-compose.yml.back` and pruning unused images). Open `http://<IP_ADDRESS>:3000` (`admin` + generated password in `wud/.env`). `mediabox.py` auto-wires `ntfy` update alerts—including excluded manual-upgrade containers (`backrest`, `gluetun`, `immich-server`, `immich-machine-learning`, and `syncthing`); set `WUD_TRIGGER_NTFY_LOCAL_AUTO=false` in `wud/.env` and recreate `wud` to disable.

### Alerting (ntfy & Uptime Kuma)

1.  **Subscribe in ntfy** (`http://<IP_ADDRESS>:2586`):
    - Sign in with `NTFY_ADMIN_USER` and `NTFY_ADMIN_PASSWORD` from `ntfy/.env` and subscribe to `NTFY_TOPIC` (default `mediabox`).
    - **Auto-wired:** WUD updates, Sonarr/Radarr/Prowlarr health and import alerts, and `change_vpn.sh --if-unhealthy` failures.
    - **Mobile push:** For remote delivery, expose `:2586` via [Tailscale](#remote-access--sharing-services-tailscale). On iOS, set `NTFY_UPSTREAM_BASE_URL=https://ntfy.sh` on `ntfy` in `docker-compose.override.yml` for instant APNs background wake-ups.
2.  **Connect Beszel, Backrest, and Uptime Kuma** (using `NTFY_TOKEN` and `NTFY_TOPIC` from `ntfy/.env`):
    - **Beszel** (`:8091`, **Settings → Notifications**) and **Backrest** (`:9898`, repo/plan hooks): `ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http`
    - **Uptime Kuma** (`:3001`): add an **Ntfy** provider pointing to `http://ntfy:8080` with **Access Token** authentication (`NTFY_TOKEN`).
3.  **Add uptime monitors**: In Uptime Kuma (`:3001`), add monitors for core services (for example `http://ntfy:8080/v1/health`, `http://beszel:8090`, `http://radarr:7878`, `http://sonarr:8989`, `http://<IP_ADDRESS>:2283`).

See [architecture.md](architecture.md#docker-socket-proxy--non-root-hardening) for ntfy auth and token details.

### Backrest (Restic Backups)

- **Attach repositories**: Open `http://<IP_ADDRESS>:9898`, create an admin login, and attach any `/repos/...` paths printed by `./mediabox.sh`.
- **Shared laptop repo safety**: Browse and restore snapshots anytime; schedule `check`/`prune` outside laptop backup windows. Never run `unlock` while a laptop backup is active.
- **Backing up Mediabox**: Immich database dumps are mounted read-only at `/userdata/immich-backups` (never back up live `immich/postgres`). Mount additional app config folders read-only via `docker-compose.override.yml`; operator-owned `chmod 600` `.env` files are intentionally unreadable to Backrest.
- **Upgrades**: Excluded from WUD auto-recreate; update with `docker compose pull backrest && docker compose up -d backrest`.

See [architecture.md](architecture.md#docker-socket-proxy--non-root-hardening) for mount and permission details.

### Bazarr (English Subtitles)

`mediabox.py` auto-configures Bazarr (`http://<IP_ADDRESS>:6767`) post-launch when its API key is discovered:

- **Connections & initial sync**: links `sonarr:8989` and `radarr:7878` (preserving existing or user-disabled connections) and triggers `update_series`/`update_movies` for newly wired apps.
- **Default English profile**: creates an `English` profile (if none exist) accepting standard English (HI allowed) plus forced English for foreign-dialogue scenes in English-audio media, assigned as the default for new Series and Movies.
- **Providers**: enables no-account defaults (`embeddedsubtitles`, `podnapisi`, `yifysubtitles`, `tvsubtitles`) when `enabled_providers` is empty. Account-based providers (for example **OpenSubtitles.com** or **Subdl**) can be added anytime under **Settings → Providers**.

### Prowlarr (Migrating from Jackett)

- **Auto-wired proxies & `*arr` apps**: `mediabox.py` idempotently registers FlareSolverr (`http://flaresolverr:8191/`, tag `flaresolverr`), Gluetun's authenticated VPN HTTP proxy (`gluetun:8118`, tag `vpn`, credentials from `gluetun/.env`), and `Sonarr`/`Radarr`/`Lidarr`/`LazyLibrarian` under **Settings → Apps** (`fullSync`, pushing added indexers directly into each app). When LazyLibrarian's API is unconfigured in `lazylibrarian/config.ini`, `mediabox.py` enables it with a generated key while `lazylibrarian` is stopped (preserving user-disabled APIs where `api_enabled = False` with an existing key) and registers `http://lazylibrarian:5299` in Prowlarr. Tag Cloudflare-protected indexers `flaresolverr` and public/ISP-blocked indexers `vpn` (keep VPN-sensitive private trackers untagged; Prowlarr applies one indexer proxy per indexer, and FlareSolverr fetches pages from its own container).
- **Optional `.env` indexer list**: add comma-separated Prowlarr `definitionName` slugs (case-insensitive and normalized to lowercase, 1–64 chars starting with a letter or digit, allowed: `a-z`, `0-9`, `.`, `_`, or `-`; spaces around commas and empty segments are ignored, duplicates dropped) to your gitignored `.env` (preserved across upgrades) to seed missing no-auth indexers idempotently on `./mediabox.sh`, plus an optional `PROWLARR_INDEXER_TAG` (`vpn` or `flaresolverr`) applied to newly added entries:

  ```env
  PROWLARR_INDEXERS=indexerone,indexertwo,indexerthree
  PROWLARR_INDEXER_TAG=vpn
  ```

  Find a definition's exact `definitionName` slug in Prowlarr's `/api/v1/indexer/schema` (or match its name in **Indexers → Add Indexer**). Indexers that require accounts, cookies, or custom settings should still be added in Prowlarr's Web UI.
- **Side-by-side operation**: Prowlarr (`http://<IP_ADDRESS>:9696`) runs alongside Jackett (`http://<IP_ADDRESS>:9117`). Jackett credentials cannot be auto-imported; use the indexer list printed by `./mediabox.sh` to add indexers natively in Prowlarr, then remove legacy Jackett Torznab feeds in `*arr` once verified.

### Recyclarr (Space-Efficient Quality Profiles)

- **What it syncs**: Daily at `04:00`, syncs `Space-Efficient 1080p` to Radarr and Sonarr (exact rules live in `recyclarr/config/recyclarr.yml`):

  | Setting | Behaviour |
  | --- | --- |
  | Qualities | Merged `1080p` (`Bluray`, `WEBDL`, `WEBRip`); Sonarr adds `HDTV-1080p` fallback; no 720p |
  | Size caps | Lowered min (`10` MB/min Radarr, `5–8` MB/min Sonarr); `max: unlimited` so large files remain fallbacks |
  | Preferred | `x265 (HD)` (`+2500`) > Radarr `<= 6 GB` (`+1000`) / `6–10 GB` (`+500`) or Sonarr `WEB-DL` (`+800`) > TRaSH tiers (`+50`–`+300`); HDR and `LQ` allowed |
  | Blocked | `DV (w/o HDR fallback)`, `AV1`, `LQ (Release Title)`, `3D`, `BR-DISK`, `Extras`, `Upscaled` |
- **Passive upgrades (no full library re-search)**: Pick `Space-Efficient 1080p` for new media (and in Seerr). To apply it to existing media without forcing a library-wide search, switch profiles via Radarr **Movies → Edit Movies** or Sonarr **Series → Mass Editor** without clicking Search.
- **Customising**: Edit `recyclarr/config/recyclarr.yml`, preview with `docker exec recyclarr recyclarr sync --preview`, and apply with `docker exec recyclarr recyclarr sync`.

### Kometa & Quickstart

`mediabox.py` creates `plex-meta-manager/config.yml` from `config.yml.template` and auto-fills blank Radarr, Sonarr, Tautulli, and claimed Plex tokens. Edit `config.yml` directly or open **Kometa Quickstart** at `http://<IP_ADDRESS>:7171` (choose external/containerized config mode and set the config path to `/kometa-config`; see the [Kometa Quickstart guide](https://kometa.wiki/en/latest/kometa/scripts/quickstart/)).

### Immich

Immich runs at `http://<IP_ADDRESS>:2283`. Keep its managed storage separate from pre-existing photo archives.

- **First-time setup**: On fresh installs, `mediabox.py` prompts to create an admin (with a custom **Storage Label** for `library/<label>/YYYY/MM/`), mints the Homepage key, and registers your optional external photo library. On an existing instance, `mediabox.py` can sign in as an existing admin to generate the Homepage key.
- **Importing existing photos**: Copy a folder into Immich's managed library via `./mediabox.sh` or run:

  ```bash
  ./mediabox.sh --import-immich /path/to/existing/photos
  ```

- **Phone backup**: Never run two-way file sync against Immich's managed storage; mirror it Send-Only from the NAS if backing it up elsewhere.
- **Upgrades**: Excluded from WUD auto-recreate so server and ML stay version-matched. Check [Immich release notes](https://github.com/immich-app/immich/releases), then run:

  ```bash
  docker compose pull immich-server immich-machine-learning && docker compose up -d immich-server immich-machine-learning
  ```

See [architecture.md](architecture.md#immich) for storage templates, VAAPI transcoding, exclusions, and overlay details.

### Syncthing & Multi-Device Photo Sync

Syncthing runs at `http://<IP_ADDRESS>:8384`. `mediabox.py` creates the NAS folders (`Immich Library` and, when an external photo library is configured, `Photos`), populates the Homepage API key, and prompts for a Web UI login. Syncthing is excluded from WUD auto-recreate; update manually with `docker compose pull syncthing && docker compose up -d syncthing`. See [architecture.md](architecture.md#syncthing) for mount, versioning, and permission details.

#### Phone (Immich app)

1.  Install the Immich app and sign in to `http://<IP_ADDRESS>:2283` (or your Tailscale URL below).
2.  Open **Backup** (cloud icon), select albums, and enable **Automatic Background Backup** (Wi-Fi only).
3.  Set Immich's battery optimization to **Unrestricted**.
4.  Confirm recent photos appear in Immich before using Google Photos' *Free up space*.

#### Linux laptop (quick setup)

1.  Install Syncthing (`sudo pacman -S syncthing`, `sudo apt install syncthing`, or `sudo dnf install syncthing`).
2.  Copy your NAS Device ID from `http://<IP_ADDRESS>:8384` (**Actions → Show ID**).
3.  Clone this repository on the laptop and run as your regular user (not `sudo`):

    ```bash
    git clone https://github.com/kyranlange/mediabox.git && cd mediabox
    ./setup_syncthing_client.py
    ```

    *(Pass `--photos-folder-id <id>` and/or `--immich-folder-id <id>` if your NAS uses custom folder IDs.)*
4.  Accept the laptop in NAS Syncthing, tick it under **Edit → Sharing** for **Photos** and **Immich Library**, and clear **Encryption Password** if autofilled.

#### Manual laptop setup (macOS, Windows, or custom Linux)

1.  Create `.stignore` inside your local `Photos` folder before adding it to Syncthing:

    ```text
    digikam4.db*
    thumbnails-digikam.db*
    recognition.db*
    similarity.db*
    .dtrash
    .duplicates_quarantine
    .non_photo_quarantine
    **/.immich
    ```

2.  Add the NAS device with **Addresses** set to `dynamic, tcp://<IP_ADDRESS>:22000, quic://<IP_ADDRESS>:22000`.
3.  Accept the laptop on the NAS and share the folders (leave **Encryption Password** blank on both sides):
    - **Photos**: **Send & Receive**, **Staggered File Versioning** (90 days).
    - **Immich Library**: NAS **Send Only** → laptop **Receive Only**, **Staggered File Versioning** (90 days).

### Remote Access & Sharing Services (Tailscale)

Install [Tailscale](https://tailscale.com/download) natively on the Mediabox host (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`), your phone, and your laptop.

1.  **Enable HTTPS Certificates (MagicDNS is already on by default)**:
    - Open [Tailscale Admin Console → DNS](https://login.tailscale.com/admin/dns), confirm **MagicDNS** is enabled, and click **Enable HTTPS** under **HTTPS Certificates**.
    - Your Mediabox host now has a private TLS hostname (`https://<hostname>.<tailnet>.ts.net`).
2.  **Access your own services away from home**:
    - **Web/mobile apps over HTTPS (`tailscale serve`)**: proxy the apps you want on the Mediabox host (replace `<IP_ADDRESS>` with `IP_ADDRESS` from `.env`):

      ```bash
      # Immich -> https://<hostname>.<tailnet>.ts.net:2283
      sudo tailscale serve --bg --https=2283 http://<IP_ADDRESS>:2283

      # AudioBookShelf -> https://<hostname>.<tailnet>.ts.net:13378
      sudo tailscale serve --bg --https=13378 http://<IP_ADDRESS>:13378

      # ntfy -> https://<hostname>.<tailnet>.ts.net:2586 (remote push alerts)
      sudo tailscale serve --bg --https=2586 http://<IP_ADDRESS>:2586
      ```

      *(To serve Homepage at `https://<hostname>.<tailnet>.ts.net`, proxy `--https=443 http://<IP_ADDRESS>:80` and add `<hostname>.<tailnet>.ts.net` to `HOMEPAGE_ALLOWED_HOSTS` via `docker-compose.override.yml`. Inspect routes with `tailscale serve status`.)*
    - **Direct LAN access & Syncthing away from home (subnet routing)**: advertise your home LAN subnet (`CIDR_ADDRESS` from `.env`, e.g. `192.168.1.0/24` — or `<IP_ADDRESS>/32` for the Mediabox host only) so your devices reach `<IP_ADDRESS>` (including Syncthing's `:22000`) directly:

      ```bash
      echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/99-tailscale.conf
      sudo sysctl -p /etc/sysctl.d/99-tailscale.conf
      sudo tailscale up --advertise-routes=<CIDR_ADDRESS>
      ```

      Approve the route under **Admin Console → Machines → Edit route settings**.
3.  **Securely share specific services (e.g. AudioBookShelf) with relatives**:
    - **Never invite relatives into your tailnet or grant subnet routes.** Use **Node Sharing** + an `autogroup:shared` policy so they cannot reach SSH (`22`), Plex (`32400`), admin dashboards, or other LAN devices.
    - Restrict `autogroup:shared` in **Admin Console → Access Controls** to *only* the `tailscale serve` port(s) you share (replace `<mediabox-tailscale-ip>` with `tailscale ip -4`):

      ```json
      {
        "grants": [
          { "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] },
          { "src": ["autogroup:shared"], "dst": ["<mediabox-tailscale-ip>"], "ip": ["tcp:13378"] }
        ]
      }
      ```

    - Share only the Mediabox machine under **Admin Console → Machines → `...` → Share** and send the invite link.
    - Your relative creates a free Tailscale account, accepts the share link, and signs into `https://<hostname>.<tailnet>.ts.net:13378` using an account you created for them in AudioBookShelf.

## Upgrading

1.  Pull the latest changes with `git pull` (`mediabox.py` does not self-update Git).
2.  Optionally run `./mediabox.sh --doctor` to audit permissions, Gluetun, WUD overlays, and disk space before upgrading.
3.  Run `./mediabox.sh` (or `./mediabox.py`) as the same non-root user.
4.  Confirm or update your prompted paths, PIA credentials, and VPN region. `mediabox.py` backs up `.env` to `historical/env_files/` (`chmod 600`) and preserves existing secrets and custom `.env` keys.

Condition-based upgrade notes:

- **Homepage `.new` files**: `mediabox.py` 3-way merges `prep/*.yaml` into `homepage/*.yaml`. If it writes `homepage/<file>.new` (for customised files, conflicts, or a first upgrade without `homepage/.base/`), compare with `diff -u homepage/<file> homepage/<file>.new`, merge, and run `docker compose restart homepage`.
- **Retired services, permissions & leftover files**: `./mediabox.sh` automatically stops and removes retired containers (`netdata`, `ombi`, legacy `delugevpn`/`sabnzbdvpn`). If `./mediabox.sh` or `./mediabox.sh --doctor` reports ownership issues (for example on `audiobookshelf/`), legacy `${DLDIR}/completed/` folders, or obsolete `.ovpn` files, follow the printed remediation guidance and cleanup commands.
- **Git-tracked Kometa config**: If `git ls-files plex-meta-manager/config.yml` outputs a path, back up `plex-meta-manager/config.yml` before `git pull` and restore it as an untracked file afterwards.
- **Manual `docker compose` upgrades**: Outside `./mediabox.sh`, always recreate `gluetun`, `deluge`, `sabnzbd`, and `speedtest-vpn` together, and pull WUD-excluded services (`backrest`, `immich-server` + `immich-machine-learning`, `syncthing`) explicitly.

## Development & CI

Repository checks (Python unit tests + coverage, Ruff lint/format + security rules, Mypy type checking, ShellCheck on the shell shims, Gitleaks secret scanning, YAML syntax, and `docker compose config -q`) run via [Dagger](https://dagger.io/) v1.0.0 locally and in GitHub Actions (`.github/workflows/ci.yml`):

```bash
dagger check
```

## Thanks

**Thanks go out to:**

[@tom472](https://github.com/tom472/mediabox) - Started and continues to improve this project - the majority of this is from them.

[binhex](https://github.com/binhex)

[LinuxServer.io](https://github.com/linuxserver)

[Docker](https://github.com/docker)


---

If you enjoy the project -- Fuel it with some caffeine :)

[![Donate](https://img.shields.io/badge/Donate-SquareCash-brightgreen.svg)](https://cash.me/$TomMorgan)

---

## Disclaimer

THIS SOFTWARE IS PROVIDED "AS IS" AND ANY EXPRESSED OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE REGENTS OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

## License

MIT License

Copyright (c) 2017 Tom Morgan

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
