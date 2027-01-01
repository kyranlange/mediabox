# Mediabox

Mediabox is an all Docker Container based media aggregator stack.

Components include:

*   [AudioBookShelf](https://www.audiobookshelf.org)
*   [Backrest Restic Web UI](https://garethgeorge.github.io/backrest/)
*   [Bazarr subtitle manager](https://www.bazarr.media/)
*   [Beszel system & container monitoring](https://beszel.dev/)
*   [Cleanuparr queue & download hygiene](https://github.com/Cleanuparr/Cleanuparr)
*   [Deluge torrent client (routed via Gluetun VPN)](http://deluge-torrent.org/)
*   [Docker Socket Proxy](https://github.com/Tecnativa/docker-socket-proxy)
*   [Dozzle live container log viewer](https://dozzle.dev/)
*   [Flaresolverr proxy server to bypass Cloudflare protection (Used with Prowlarr / Jackett)](https://github.com/FlareSolverr/FlareSolverr)
*   [Glances system monitoring](https://nicolargo.github.io/glances/)
*   [Gluetun VPN client gateway](https://github.com/qdm12/gluetun)
*   [Homepage - Server Dashboard](https://github.com/benphelps/homepage)
*   [Immich Photo and Video Library](https://immich.app/)
*   [Jackett Tracker API and Proxy](https://github.com/Jackett/Jackett)
*   [Jellyfin Free Software Media System](https://github.com/jellyfin/jellyfin)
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

*   [Ubuntu Server 24.04+](https://ubuntu.com/download/server) (includes Python 3.12+)
*   [VPN account from Private Internet Access](https://www.privateinternetaccess.com/) (see the [Gluetun wiki](https://github.com/qdm12/gluetun-wiki) if you want to use a different VPN provider)
*   [Git](https://git-scm.com/)
*   [Python 3](https://www.python.org/) (standard library only; included with Ubuntu Server 24.04+)
*   OpenSSL command (used to generate PIA WireGuard keys)
*   [Docker Engine](https://docs.docker.com/engine/install/ubuntu/)
*   [Docker Compose plugin](https://docs.docker.com/compose/install/linux/)

### **PLEASE NOTE**

`mediabox.py` uses the modern `docker compose` command and requires the Docker Compose plugin. The script does not install or update Docker components; update Docker Engine and Compose through the system package manager.

### Installation

Follow Docker's official instructions to install [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/) and the [Docker Compose plugin](https://docs.docker.com/compose/install/linux/). If Docker is already installed, follow Docker's instructions for resolving conflicting packages instead of removing packages blindly.

Install Git, curl, OpenSSL, and Python 3 (if not already present), then verify the Compose plugin:

```bash
sudo apt update
sudo apt install curl git openssl python3
docker compose version
```

Gluetun requires the host `/dev/net/tun` device (enabled by default on Ubuntu Server).

## Using Mediabox

Once the prerequisites are all taken care of you can move forward with using mediabox.

1.  Create the `mediabox` system account used as the container UID/GID: `$ sudo adduser --no-create-home --shell /bin/false --group --system mediabox`

2.  Add the `mediabox` account to the Docker group, and add the account you will use to run the setup script to both the `docker` and `mediabox` groups (membership in `mediabox` lets `mediabox.py` create `plex-meta-manager/config.yml` as group `mediabox` with mode `0640`):

    ```bash
    sudo usermod -aG docker mediabox
    sudo usermod -aG docker,mediabox "$USER"
    ```

    Log out and back in so the new group memberships take effect. Membership in the Docker group grants root-equivalent access to the host.

3.  Clone the repository and move it to `/opt`:

    ```bash
    git clone https://github.com/kyranlange/mediabox.git
    sudo mv mediabox /opt/
    cd /opt/mediabox/
    ```

4.  Run `./mediabox.sh` (or `./mediabox.py`) as the non-root account that owns the checkout and has Docker access. Do not run it with `sudo`; `mediabox.py` exits if run as root. Containers run with the `mediabox` account's UID/GID.

5.  Configure Kometa in `plex-meta-manager/config.yml` (`mediabox.py` creates it from `plex-meta-manager/config.yml.template` when missing, auto-fills blank Radarr, Sonarr, Tautulli, and claimed Plex tokens after startup without overwriting existing values), or use Kometa Quickstart at `http://<IP_ADDRESS>:7171`. See the [Kometa Quickstart guide](https://kometa.wiki/en/latest/kometa/scripts/quickstart/) for setup details.

### CLI options

`./mediabox.sh` and `./mediabox.py` accept the same flags (pass `--help` for full usage). Standalone flags are mutually exclusive and never run as root:

| Command | Effect | Stops stack? |
| --- | --- | --- |
| `./mediabox.sh` | Interactive first-time setup or non-destructive upgrade | Yes (on upgrade) |
| `./mediabox.sh --doctor` | Read-only audit of secret modes, mount writability, Gluetun health + forwarded port, WUD overlay safety, disk space, and stale legacy items | No |
| `./mediabox.sh --sync-homepage` | 3-way merge `prep/*.yaml` into `homepage/` and restart only `homepage` | No |
| `./mediabox.sh --discover-keys` | Backfill blank `homepage/.env`, Kometa, and Recyclarr keys from running services (recreating `homepage` only if `homepage/.env` changed) | No |
| `./mediabox.sh --import-immich [PATH]` | Import an existing photo folder into Immich via ephemeral `immich-cli` | No |

### Setup prompts

On first setup, `mediabox.py` prompts for:

1.  Your Private Internet Access credentials
    *   **username**
    *   **password**

2.  An optional Plex Claim Token from [plex.tv/claim](https://www.plex.tv/claim) to claim a new server on first boot.

3.  Paths for downloads, TV, miscellaneous files, movies, music, books, podcasts, managed photo storage for Immich (`PHOTODIR`, kept separate from any existing photo archive), an optional external photo library (`IMMICH_EXTERNAL_PHOTODIR`, mounted read-write in place inside `immich-server` and `syncthing`), an optional unified `/data` media root (`MEDIAROOT`, enabling hardlinks and atomic moves across downloaders, `*arr`, and Plex via `docker-compose.unified-media.yml`), and an optional Restic repository directory (`BACKREST_REPOS_DIR`, mounted at `/repos` in `backrest` via `docker-compose.backrest-repos.yml`). Press Tab to autocomplete paths, enter `?` to browse folders interactively, or press Enter to use default directories under the repository (or skip optional overlays).

4.  A username and password for the Deluge daemon.

5.  Optional Kometa API tokens (press Enter to skip and configure later via Kometa Quickstart).

6.  Whether to import an existing photo directory into Immich after startup (validated upfront so the source does not overlap `PHOTODIR`, `IMMICH_EXTERNAL_PHOTODIR`, or the Mediabox repository).

7.  A PIA region that supports port forwarding (for Gluetun).

Upon completion, `mediabox.py` launches the Mediabox containers.

Portainer CE is included. Set an administrator password on first login.

## Day One Stuff

Once it is up and running, some configuration is required

### Homepage

Homepage keeps widget API keys and passwords in `homepage/.env`, a private file (`chmod 600`) that Git ignores. `mediabox.py` creates this file and automatically fills available keys for Radarr, Sonarr, Lidarr, Bazarr, Prowlarr, Seerr, SABnzbd, Tautulli, Plex, and Syncthing without replacing existing values. After starting the Speedtest Tracker containers, `mediabox.py` creates a separate **Read Results** API token for each tracker, saves both tokens in `homepage/.env`, and recreates Homepage. Existing tokens are preserved.

If setup warns that it could not create a Speedtest token, create one with **Read Results** access at each tracker, then add it to `homepage/.env`:

- Direct: `http://<IP_ADDRESS>:8765/admin/api-tokens`
- VPN: `http://<IP_ADDRESS>:8766/admin/api-tokens`

```dotenv
HOMEPAGE_VAR_SPEEDTEST_API_KEY=<direct tracker token>
HOMEPAGE_VAR_SPEEDTEST_VPN_API_KEY=<VPN tracker token>
```

`HOMEPAGE_VAR_DELUGE_PASSWORD` is the Deluge **Web UI** password, not necessarily its daemon RPC password. `mediabox.py` configures Tautulli to use Plex SSL when Plex has a `*.plex.direct` certificate; if your router blocks DNS rebinding, allow `plex.direct` so containers can resolve the LAN address. See the [Homepage widget documentation](https://gethomepage.dev/widgets/) for details.

### VPN (Gluetun)

All `deluge` and `sabnzbd` traffic routes exclusively through Gluetun's PIA WireGuard tunnel, so downloads stop rather than leaking if the VPN drops. `mediabox.py` registers a region-specific WireGuard key with PIA and stores the private key and endpoint in `gluetun/.env` (`chmod 600`, gitignored); OpenSSL generates the key.

- **Speed comparison**: the direct and Gluetun-routed Speedtest Tracker dashboards are available at `http://<IP_ADDRESS>:8765` and `http://<IP_ADDRESS>:8766`. Direct tests run hourly at :00 and VPN tests hourly at :30. Tests consume bandwidth; this measures general network throughput, not the speed of a particular Usenet server.
- **Port forwarding**: Gluetun requests a PIA forwarded port automatically and `deluge` syncs to it with no manual port setup.
- **HTTP proxy**: An authenticated VPN HTTP proxy is available at `http://<IP_ADDRESS>:8118` (generated credentials are stored in `gluetun/.env`).
- **Changing regions or refreshing WireGuard**: Run `./change_vpn.sh` (or `./change_vpn.py`) to provision a fresh WireGuard key/endpoint for one PIA port-forwarding region, update the region, and recreate `gluetun`, `deluge`, `sabnzbd`, and `speedtest-vpn` together. Pass `--refresh` to re-register the current `VPN_REGION` non-interactively, or `--if-unhealthy` to refresh only when `gluetun` is running and unhealthy.
- **Automating WireGuard refresh**: Gluetun sends a 25-second WireGuard keepalive (`WIREGUARD_PERSISTENT_KEEPALIVE_INTERVAL=25s`), and refreshes rotate away from the previous gateway when other endpoints exist in the region. To recover automatically if a PIA gateway reboots or evicts the peer, add a `crontab -e` entry as the non-root user that runs `mediabox.py`:

  ```cron
  */15 * * * * flock -n /tmp/mediabox-vpn-refresh.lock /opt/mediabox/change_vpn.sh --if-unhealthy
  ```

  Replace `--if-unhealthy` with `--refresh` on a daily schedule (for example `0 4 * * *`) if you prefer proactive key rotation.
- **Rolling back to OpenVPN**: Before switching back to an OpenVPN checkout, remove `# PIA_WG_REGION=`, `SERVER_NAMES`, and `WIREGUARD_*` lines from `gluetun/.env` so stale server pins do not conflict with `SERVER_REGIONS`.
- **Updating or restarting Gluetun**: Because `deluge`, `sabnzbd`, and `speedtest-vpn` share Gluetun's network stack, WUD watches `gluetun` for updates but skips auto-recreating it. Whenever you update or restart `gluetun`, recreate all four together:

  ```bash
  docker compose pull gluetun && docker compose up -d --force-recreate gluetun deluge sabnzbd speedtest-vpn
  ```

### WUD

WUD checks container images every six hours and automatically updates Compose-managed containers. It backs up changes to `docker-compose.yml.back` and removes unused old images after successful updates. Open the dashboard at `http://<IP_ADDRESS>:3000`; the initial username is `admin`, and the generated password is stored in `wud/.env`. `mediabox.py` wires an optional `ntfy.local` batch trigger into `wud/.env` once `ntfy` initializes so updates (including excluded manual-upgrade containers `backrest`, `gluetun`, `immich-server`, `immich-machine-learning`, and `syncthing`) alert via `ntfy`; set `WUD_TRIGGER_NTFY_LOCAL_AUTO=false` in `wud/.env` and recreate `wud` to disable it. For the Homepage status widget, create a read-only Personal API Token under **My Profile → Personal API Tokens** and save it as `HOMEPAGE_VAR_WUD_API_KEY` in `homepage/.env`. Keep the dashboard on a trusted network.

### Beszel & Dozzle

- **Beszel** (`http://<IP_ADDRESS>:8091`, LAN-only): Create an admin account on first visit, then click **Add System** and enter `/beszel_socket/beszel.sock` as the **Host / IP** (`mediabox.py` automatically copies the hub's public key into `beszel/.env` and recreates `beszel-agent`). For the Homepage widget, set `HOMEPAGE_VAR_BESZEL_USERNAME` (admin email) and `HOMEPAGE_VAR_BESZEL_PASSWORD` in `homepage/.env` and recreate Homepage.
- **Dozzle** (`http://<IP_ADDRESS>:8888`, LAN-only): Streams live container logs read-only through `dockerproxy` with no additional setup.

### Alerting (ntfy & Uptime Kuma)

- **ntfy** (`http://<IP_ADDRESS>:2586`, LAN-only): Runs with `deny-all` default access. `mediabox.py` polls `/v1/health`, creates `NTFY_ADMIN_USER`/`NTFY_ADMIN_PASSWORD` in `ntfy/.env` (`chmod 600`) for operator login and subscription, mints `NTFY_TOKEN` for a separate non-admin `publisher` account scoped write-only to `NTFY_TOPIC` (default `mediabox`), auto-wires WUD (`wud/.env`), Sonarr, Radarr, Prowlarr (high-signal health, import-failure, and manual-interaction alerts), and `change_vpn.sh --if-unhealthy`, and prints a post-launch checklist with an optional test notification. If upgrading from an earlier Phase 3 install with an admin-owned `NTFY_TOKEN`, clear `NTFY_TOKEN=` in `ntfy/.env` (and update `wud/.env`, Beszel, Uptime Kuma, Backrest, Sonarr, and Radarr) then re-run `./mediabox.sh` to rotate to a write-only token. Sign in at `http://<IP_ADDRESS>:2586` (or via `tailscale serve --bg --https=2586 http://<IP_ADDRESS>:2586` in the ntfy mobile app) using `NTFY_ADMIN_USER` / `NTFY_ADMIN_PASSWORD` from `ntfy/.env` and subscribe to `NTFY_TOPIC`. On iOS, set `NTFY_UPSTREAM_BASE_URL=https://ntfy.sh` on `ntfy` in `docker-compose.override.yml` for instant APNs background wake-ups (only empty poll IDs transit `ntfy.sh`).
- **Beszel → ntfy**: Under Beszel **Settings → Notifications**, add Shoutrrr URL `ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http` using values from `ntfy/.env`.
- **Uptime Kuma** (`http://<IP_ADDRESS>:3001`, LAN-only): Create an admin account on first visit, add monitors (for example `http://ntfy:8080/v1/health`, `http://beszel:8090`, `http://radarr:7878`, `http://sonarr:8989`, `http://<IP_ADDRESS>:2283`), and configure an **Ntfy** notification provider pointing to `http://ntfy:8080` with **Access Token** authentication (`NTFY_TOKEN` from `ntfy/.env`). For the Homepage widget, create a Status Page in Uptime Kuma, set its slug as `HOMEPAGE_VAR_UPTIME_KUMA_SLUG` in `homepage/.env`, and recreate Homepage.

### Backrest (Restic Backups)

- **Setup** (`http://<IP_ADDRESS>:9898`, LAN-only): Create an admin login on first visit. Backrest mounts `${PHOTODIR}/backups` read-only at `/userdata/immich-backups` (Immich's automated PostgreSQL dumps). Set `BACKREST_REPOS_DIR` during `./mediabox.sh` to mount local/NAS Restic repositories at `/repos` via `docker-compose.backrest-repos.yml` (`backrest` is excluded from WUD auto-recreate so `/repos` is never dropped; update manually with `docker compose pull backrest && docker compose up -d backrest`). `mediabox.py` scans `BACKREST_REPOS_DIR` read-only and prints detected `/repos/...` paths to attach in Backrest's Web UI without modifying `backrest/config/config.json`.
- **Shared laptop Restic repo safety**: Browse and restore snapshots on demand, and schedule `check` / `prune` jobs outside your laptop's backup window. Never run `unlock` in Backrest while a laptop backup is actively running.
- **Daily Mediabox snapshots**: Mount any extra read-only app config folders (for example `./radarr:/userdata/radarr:ro`) via `docker-compose.override.yml`. Never mount live `immich/postgres` — back up `/userdata/immich-backups` instead. Generated `chmod 600` `.env` files are owned by the setup operator rather than `mediabox`, so Backrest cannot read them directly.
- **Notifications**: Add Shoutrrr URL `ntfy://:<NTFY_TOKEN>@ntfy:8080/<NTFY_TOPIC>?scheme=http` in Backrest's repository or plan hooks (using values from `ntfy/.env`).

### Prowlarr (Migrating from Jackett)

- **Side-by-side operation**: Prowlarr (`http://<IP_ADDRESS>:9696`, LAN-only) runs alongside Jackett (`http://<IP_ADDRESS>:9117`) so existing trackers stay online while you move them. Jackett's per-indexer credentials are encrypted with ASP.NET Core DataProtection keys and cannot be auto-imported; `mediabox.py` auto-discovers `HOMEPAGE_VAR_PROWLARR_API_KEY`, registers high-signal `ntfy` health alerts, and prints a secret-free list of detected `jackett/Jackett/Indexers/*.json` names.
- **FlareSolverr proxy**: Under **Settings → Indexers → Indexer Proxies**, add a FlareSolverr proxy pointing to `http://flaresolverr:8191` with tag `flaresolverr`, then apply the same tag to Cloudflare-protected indexers.
- **Sync `*arr` apps**: Add indexers natively in Prowlarr using Jackett as a reference, then add applications under **Settings → Apps** using internal container URLs (`http://sonarr:8989`, `http://radarr:7878`, `http://lidarr:8686`). Once verified, remove the old Jackett Torznab feeds inside Sonarr, Radarr, and Lidarr so duplicates are not queried.

### Recyclarr (Space-Efficient Quality Profiles)

- **Headless sync**: Runs `ghcr.io/recyclarr/recyclarr:9` (MIT) on `mediabox` with zero published LAN ports and a generated `RECYCLARR_API_KEY` in `recyclarr/.env` (`chmod 600`). `mediabox.py` seeds `recyclarr/config/settings.yml` (daily `04:00` schedule) and `recyclarr/config/recyclarr.yml`, and backfills blank `*arr` keys into `recyclarr/config/secrets.yml` (`0640`, group `mediabox`) without overwriting edits.
- **Pre-configured profile (`Space-Efficient 1080p`)**: Backed by Radarr `HD Bluray + WEB` and Sonarr `WEB-1080p` (HDR allowed) with `preferred_ratio: 0.0` (targeting the smaller end of each quality size slider) and positive scoring (`+250`) for `x265 (HD)` while neutralizing TRaSH's `x265 (no HDR/DV)` block (`0`) and preserving low-quality release blocks.
- **Passive upgrades (no full library re-search)**: Recyclarr never triggers a library search. Select `Space-Efficient 1080p` for new media (and in Seerr); switch existing items once via Radarr **Movies → Edit Movies** or Sonarr **Series → Mass Editor** without clicking Search so upgrades happen passively via RSS.
- **Previewing edits**: After editing `recyclarr/config/recyclarr.yml`, dry-run changes with `docker exec recyclarr recyclarr sync --preview`, then apply with `docker exec recyclarr recyclarr sync`.

### Kometa Quickstart

Kometa Quickstart is available at `http://<IP_ADDRESS>:7171`. Its application data is stored in `kometa-quickstart/`; the existing Kometa configuration is mounted at `/kometa-config`. To work with the configuration used by the Kometa container, choose Quickstart's external/containerized config mode and set its config path to `/kometa-config`. Kometa continues to run in its separate container. Keep port 7171 on a trusted network; do not expose it directly to the internet.

### Immich

Immich is available at `http://<IP_ADDRESS>:2283`. Keep its managed storage (`PHOTODIR`) separate from any pre-existing photo archive.

- **First-time setup**: On a fresh install, `mediabox.py` prompts to create the initial Immich administrator (including a custom **Storage Label** for `library/<label>/YYYY/MM/`), configures the Homepage widget API key, and registers your optional external photo library (`IMMICH_EXTERNAL_PHOTODIR`, mounted at `/external-photos` with default exclusions for `.private` and hidden/sync folders). On an existing instance, `mediabox.py` can also sign in as an existing admin to generate the Homepage key.
- **Importing existing photos**: To copy an existing photo folder into Immich's managed library instead of mounting it as an external library, accept the import prompt during `./mediabox.sh` or run:

  ```bash
  ./mediabox.sh --import-immich /path/to/existing/photos
  ```

- **Phone backup**: Install the Immich mobile app to automatically back up phone photos into `${PHOTODIR}/library/<storage_label>/YYYY/MM/`. Never run two-way file sync against `${PHOTODIR}` — mirror it Send-Only from the NAS if backing it up to another machine.
- **Upgrades**: Immich is excluded from WUD auto-recreate so server and machine learning stay version-matched. Review [Immich release notes](https://github.com/immich-app/immich/releases), then update both together:

  ```bash
  docker compose pull immich-server immich-machine-learning && docker compose up -d immich-server immich-machine-learning
  ```

See [architecture.md](architecture.md#immich) for storage template overrides, hardware transcoding (VAAPI), external library exclusion patterns, permissions, and Compose overlay details.

### Syncthing & Multi-Device Photo Sync

Syncthing is available at `http://<IP_ADDRESS>:8384` (LAN-only). `mediabox.py` automatically creates the NAS sync folders (`Immich Library` and, when `IMMICH_EXTERNAL_PHOTODIR` is set, `Photos`), populates the Homepage API key, and prompts for a Web UI login. Because `syncthing` uses `docker-compose.immich-external.yml` when `IMMICH_EXTERNAL_PHOTODIR` is set, WUD watches `syncthing` for updates but skips auto-recreating it; update manually with `docker compose pull syncthing && docker compose up -d syncthing`. See [architecture.md](architecture.md#syncthing) for mount, versioning, and permission details.

#### Phone (Immich app)

1. Install the Immich app and sign in to `http://<IP_ADDRESS>:2283` (or your Tailscale URL below).
2. Open **Backup** (cloud icon), select the albums to back up, and enable **Automatic Background Backup** (Wi-Fi only).
3. Set Immich's battery optimization to **Unrestricted**.
4. Before using Google Photos' *Free up space*, confirm recent photos show backed up in Immich.

#### Linux laptop (quick setup)

1. Install Syncthing via your package manager:
   - Arch / EndeavourOS: `sudo pacman -S syncthing`
   - Debian / Ubuntu: `sudo apt install syncthing`
   - Fedora: `sudo dnf install syncthing`
2. Get your NAS Device ID from `http://<IP_ADDRESS>:8384` (**Actions → Show ID**).
3. Clone this repository on the laptop and run the client setup script as your regular user (not `sudo`):

   ```bash
   git clone https://github.com/kyranlange/mediabox.git && cd mediabox
   ./setup_syncthing_client.py
   ```

   *(If your NAS already has manually created folders with custom IDs, pass `--photos-folder-id <id>` and/or `--immich-folder-id <id>` so the IDs match.)*
4. Finish pairing in NAS Syncthing (`http://<IP_ADDRESS>:8384`):
   - Accept the new laptop device.
   - Under **Photos** and **Immich Library**, open **Edit → Sharing** and tick the laptop.
   - Clear **Encryption Password** if your browser password manager autofilled it (a non-blank password causes `Failed to verify encryption consistency`).

#### Manual laptop setup (macOS, Windows, or custom Linux)

1. Before adding `Photos` to Syncthing, create `.stignore` in your local `Photos` folder (leave `.private` out so it backs up to the NAS):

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

2. Add the NAS as a remote device on the laptop:
   - Set **Addresses** to `dynamic, tcp://<IP_ADDRESS>:22000, quic://<IP_ADDRESS>:22000` (required for direct LAN sync).
3. Accept the laptop on the NAS and share the folders (leave **Encryption Password** blank on both sides):
   - **Photos**: **Send & Receive**, **Staggered File Versioning** (90 days).
   - **Immich Library**: NAS **Send Only** → laptop **Receive Only**, **Staggered File Versioning** (90 days).
4. *(Only if recreating `/data/immich-library` manually on the NAS)* Set **Actions → Advanced → Folders → `<folder>` → Marker Name** to `.immich` (not inside the folder's Edit popup; if syncing a single subfolder, create `.stfolder` inside it on the host first).

### Remote Access & Sharing Services (Tailscale)

Install [Tailscale](https://tailscale.com/download) natively on the Mediabox host (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`), your phone, and your laptop.

1. **Enable HTTPS Certificates (MagicDNS is already on by default)**:
   - Open [Tailscale Admin Console → DNS](https://login.tailscale.com/admin/dns), confirm **MagicDNS** is enabled, and click **Enable HTTPS** under **HTTPS Certificates**.
   - Your Mediabox host now has a private TLS hostname (`https://<hostname>.<tailnet>.ts.net`).
2. **Access your own services away from home**:
   - **Web/mobile apps over HTTPS (`tailscale serve`)**: because Mediabox binds containers to your LAN `IP_ADDRESS`, proxy the apps you want on the Mediabox host (replace `<IP_ADDRESS>` with `IP_ADDRESS` from `.env`):

     ```bash
     # Immich -> https://<hostname>.<tailnet>.ts.net:2283
     sudo tailscale serve --bg --https=2283 http://<IP_ADDRESS>:2283

     # AudioBookShelf -> https://<hostname>.<tailnet>.ts.net:13378
     sudo tailscale serve --bg --https=13378 http://<IP_ADDRESS>:13378
     ```

     *(To serve Homepage at `https://<hostname>.<tailnet>.ts.net`, proxy `--https=443 http://<IP_ADDRESS>:80` and add `<hostname>.<tailnet>.ts.net` to `HOMEPAGE_ALLOWED_HOSTS` via `docker-compose.override.yml`. Inspect routes with `tailscale serve status`.)*
   - **Direct LAN access & Syncthing away from home (subnet routing)**: advertise your home LAN subnet (`CIDR_ADDRESS` from `.env`, e.g. `192.168.1.0/24` — or `<IP_ADDRESS>/32` to route only the Mediabox host) so your own devices reach `<IP_ADDRESS>` (including Syncthing's `:22000`) directly:

     ```bash
     echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/99-tailscale.conf
     sudo sysctl -p /etc/sysctl.d/99-tailscale.conf
     sudo tailscale up --advertise-routes=<CIDR_ADDRESS>
     ```

     Approve the subnet route under **Admin Console → Machines → Edit route settings**.
3. **Securely share specific services (e.g. AudioBookShelf) with relatives**:
   - **Never invite relatives into your tailnet or grant them subnet routes.** Use **Node Sharing** + an `autogroup:shared` policy so they cannot reach SSH (`22`), Plex (`32400`), admin dashboards, or other LAN devices.
   - First, restrict `autogroup:shared` in **Admin Console → Access Controls** to *only* the `tailscale serve` port(s) you want to share (replace `<mediabox-tailscale-ip>` with `tailscale ip -4` on the host):

     ```json
     {
       "grants": [
         { "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] },
         { "src": ["autogroup:shared"], "dst": ["<mediabox-tailscale-ip>"], "ip": ["tcp:13378"] }
       ]
     }
     ```

   - Share only the Mediabox machine under **Admin Console → Machines → `...` → Share** and send your relative the invite link.
   - **On the relative's device**: they create a free Tailscale account, install the Tailscale app, accept your share link, and sign into `https://<hostname>.<tailnet>.ts.net:13378` in the AudioBookShelf app or browser using an account you created for them in AudioBookShelf.

## Upgrading

1.  Pull the latest repository changes with `git pull` (`mediabox.py` does not self-update Git).
2.  Optionally run `./mediabox.sh --doctor` to audit permissions, Gluetun, WUD overlays, and disk space before upgrading (see [CLI options](#cli-options) for non-disruptive subcommands).
3.  Run `./mediabox.sh` (or `./mediabox.py`) as the same non-root user.
4.  Confirm or update your existing media paths, PIA credentials, and VPN region when prompted. `mediabox.py` backs up `.env` to `historical/env_files/` (`chmod 600`), preserves `APP_KEY` and any extra `.env` keys (such as FlareSolverr's `LOG_LEVEL`), and keeps existing generated secrets intact.

Notes for upgrades:

- **Homepage configs**: `mediabox.py` 3-way merges `prep/*.yaml` updates into `homepage/*.yaml` against saved baselines in `homepage/.base/`. On a first upgrade without a baseline, `mediabox.py` leaves live `homepage/*.yaml` files untouched, writes `homepage/<file>.new` for review (`diff -u homepage/<file> homepage/<file>.new`), and seeds `homepage/.base/<file>` so future updates merge automatically. Merge conflicts likewise leave live files and `.base/` untouched and write `.new`.
- **Upgrading from older checkouts**:
  - `mediabox.py` now pre-creates `${DLDIR}/complete`, `${DLDIR}/complete/books`, and `${DLDIR}/incomplete` to match `docker-compose.yml` (and warns if Docker previously created them as `root:root`). Any existing `${DLDIR}/completed` directory is left untouched; see [architecture.md](architecture.md#downloads--unified-media-layout-hardlinks) for optional unified `/data` hardlink setup (`MEDIAROOT`).
  - Bridge services (including `gluetun`) now share the dedicated `mediabox` Compose network; if applying `docker-compose.yml` manually instead of via `./mediabox.sh`, recreate `gluetun`, `deluge`, `sabnzbd`, and `speedtest-vpn` together (`docker compose up -d --force-recreate gluetun deluge sabnzbd speedtest-vpn`).
  - `netdata` has been replaced by **Beszel** (`:8091`) and **Dozzle** (`:8888`); `mediabox.py` automatically stops and removes the retired `netdata` container on upgrade.
  - `ombi` has been replaced by **Seerr** (`:5055`); `mediabox.py` automatically stops and removes the retired `ombi` container on upgrade (leaving `./ombi` untouched on disk).
  - `audiobookshelf` now runs as the non-root `mediabox` user (`PUID:PGID`); if upgrading from an older checkout where `audiobookshelf` ran as `root`, fix ownership on `audiobookshelf/` (`sudo chown -R <PUID>:<PGID> audiobookshelf`, reported automatically by `mediabox.py`) as well as any legacy root-owned subfolders AudioBookShelf created under `${PODCASTDIR}` (and `${BOOKDIR}/Audio Books` if it writes metadata/covers there).
  - `dockerproxy` is now isolated on an internal Docker network (no LAN port `2375`); `mediabox.py` merges `host: dockerproxy` into `homepage/docker.yaml` automatically, or writes `homepage/docker.yaml.new` if `homepage/docker.yaml` was customised or lacks a `homepage/.base/docker.yaml` baseline (Homepage Docker widgets stay disconnected until `.new` is applied and `homepage` is restarted).
  - If `plex-meta-manager/config.yml` was tracked in Git on your checkout, back it up before `git pull` and restore it as an untracked file afterwards.
  - When upgrading from legacy `delugevpn`/`sabnzbdvpn` images, `mediabox.py` stops and removes retired containers while keeping `./delugevpn/config` and `./sabnzbdvpn/config` in place; remove any obsolete OpenVPN files `mediabox.py` reports once Gluetun is confirmed working.

## Development & CI

Repository checks (Python unit tests + `lib/` coverage, Ruff lint/format + security rules, Mypy type checking, ShellCheck on the shell shims, Gitleaks secret scanning, YAML syntax, and `docker compose config -q`) run via [Dagger](https://dagger.io/) v1.0.0 both locally and in GitHub Actions (`.github/workflows/ci.yml`):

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
