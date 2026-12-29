# Mediabox

Mediabox is an all Docker Container based media aggregator stack.

Components include:

*   [AudioBookShelf](https://www.audiobookshelf.org)
*   [Deluge torrent client (routed via Gluetun VPN)](http://deluge-torrent.org/)
*   [Docker Socket Proxy](https://github.com/Tecnativa/docker-socket-proxy)
*   [Flaresolverr proxy server to bypass Cloudflare protection (Used with Jackett)](https://github.com/FlareSolverr/FlareSolverr)
*   [Glances system monitoring](https://nicolargo.github.io/glances/)
*   [Gluetun VPN client gateway](https://github.com/qdm12/gluetun)
*   [Homepage - Server Dashboard](https://github.com/benphelps/homepage)
*   [Immich Photo and Video Library](https://immich.app/)
*   [Jackett Tracker API and Proxy](https://github.com/Jackett/Jackett)
*   [Jellyfin Free Software Media System](https://github.com/jellyfin/jellyfin)
*   [LazyLibrarian Book collection manager](https://lazylibrarian.gitlab.io/)
*   [Lidarr Music collection manager](https://lidarr.audio/)
*   [Kometa](https://kometa.wiki/)
*   [Kometa Quickstart](https://kometa.wiki/en/latest/kometa/scripts/quickstart/)
*   [MeTube Web GUI for youtube-dl](https://github.com/alexta69/metube)
*   [NetData System Monitoring](https://github.com/netdata/netdata)
*   [Ombi media assistant](http://www.ombi.io/)
*   [WUD - What's Up Docker](https://getwud.app/)
*   [Plex media server](https://www.plex.tv/)
*   [Portainer Docker Container manager](https://portainer.io/)
*   [Radarr movie library manager](https://radarr.video/)
*   [SABnzbd Usenet download tool (routed via Gluetun VPN)](https://github.com/sabnzbd/sabnzbd)
*   [Sonarr TV library manager](https://sonarr.tv/)
*   [Speedtest Tracker](https://github.com/alexjustesen/speedtest-tracker) (direct and Gluetun VPN history)
*   [Tautulli Plex Media Server monitor](https://github.com/tautulli/tautulli)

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

### Setup prompts

On first setup, `mediabox.py` prompts for:

1.  Your Private Internet Access credentials
    *   **username**
    *   **password**

2.  An optional Plex Claim Token from [plex.tv/claim](https://www.plex.tv/claim) to claim a new server on first boot.

3.  Paths for downloads, TV, miscellaneous files, movies, music, books, podcasts, managed photo storage for Immich (`PHOTODIR`, kept separate from any existing photo archive), and an optional external photo library (`IMMICH_EXTERNAL_PHOTODIR`, mounted read-write in place inside `immich-server`). Press Tab to autocomplete paths, enter `?` to browse folders interactively, or press Enter to use default directories under the repository (or skip the optional external photo library).

4.  A username and password for the Deluge daemon.

5.  Optional Kometa API tokens (press Enter to skip and configure later via Kometa Quickstart).

6.  Whether to import an existing photo directory into Immich after startup (validated upfront so the source does not overlap `PHOTODIR`, `IMMICH_EXTERNAL_PHOTODIR`, or the Mediabox repository).

7.  A PIA region that supports port forwarding (for Gluetun).

Upon completion, `mediabox.py` launches the Mediabox containers.

Portainer CE is included. Set an administrator password on first login.

## Day One Stuff

Once it is up and running, some configuration is required

### Homepage

Homepage keeps widget API keys and passwords in `homepage/.env`, a private file (`chmod 600`) that Git ignores. `mediabox.py` creates this file and automatically fills available keys for Radarr, Sonarr, Lidarr, SABnzbd, Tautulli, and Plex without replacing existing values. After starting the Speedtest Tracker containers, `mediabox.py` creates a separate **Read Results** API token for each tracker, saves both tokens in `homepage/.env`, and recreates Homepage. Existing tokens are preserved.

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

WUD checks container images every six hours and automatically updates Compose-managed containers. It backs up changes to `docker-compose.yml.back` and removes unused old images after successful updates. Open the dashboard at `http://<IP_ADDRESS>:3000`; the initial username is `admin`, and the generated password is stored in `wud/.env`. For the Homepage status widget, create a read-only Personal API Token under **My Profile → Personal API Tokens** and save it as `HOMEPAGE_VAR_WUD_API_KEY` in `homepage/.env`. Keep the dashboard on a trusted network.

### Kometa Quickstart

Kometa Quickstart is available at `http://<IP_ADDRESS>:7171`. Its application data is stored in `kometa-quickstart/`; the existing Kometa configuration is mounted at `/kometa-config`. To work with the configuration used by the Kometa container, choose Quickstart's external/containerized config mode and set its config path to `/kometa-config`. Kometa continues to run in its separate container. Keep port 7171 on a trusted network; do not expose it directly to the internet.

### Immich

Immich is available at `http://<IP_ADDRESS>:2283` and stores managed media in `${PHOTODIR}` and PostgreSQL/cache data locally under `immich/` (generated database credentials are in `immich/.env`, mode `600`). Keep `${PHOTODIR}` separate from any pre-existing photo archive — Immich only tracks files uploaded through Immich (web UI, mobile app, or CLI). When the operator belongs to group `mediabox`, `mediabox.py` applies group-writable (`2775`) permissions to `${PHOTODIR}`, `immich/cache`, and `immich/model-cache` automatically.

- **Admin & Homepage widget**: On post-launch, when `HOMEPAGE_VAR_IMMICH_API_KEY` is blank, `mediabox.py` optionally prompts to create the initial Immich administrator (including an optional **Storage Label** for `library/<label>/YYYY/MM`, replacing Immich's default `admin` label on fresh sign-up) or sign in as an existing admin, mints a `server.statistics`-only API key into `homepage/.env`, revokes the temporary session, and recreates Homepage without storing the admin password. You can also create a key manually under **Account Settings → API Keys**, or change an already-initialized user's storage label under **Administration → Users → Edit**.
- **External photo library**: Set `IMMICH_EXTERNAL_PHOTODIR` during setup (or enter `none` on an upgrade to disable) to mount an existing photo archive into `immich-server` at `/external-photos` (read-write, via `docker-compose.immich-external.yml` in `COMPOSE_FILE`). `mediabox.py` validates that the path exists, is not a symlink, and does not overlap `PHOTODIR` or the Mediabox repo, warns if `mediabox` lacks write access, and automatically registers `/external-photos` via Immich's API (idempotently, triggering an initial scan on first registration). Extra external mounts can still be added in `docker-compose.override.yml`; re-run `./mediabox.sh` (or append `:docker-compose.override.yml` to `COMPOSE_FILE` in `.env`) so Compose loads the override alongside `COMPOSE_FILE`.
- **Storage layout & importing existing photos**: Immich's storage template is enabled via `IMMICH_CONFIG_STORAGE_TEMPLATE_*` (`{{y}}/{{MM}}/{{filename}}`), organizing new uploads under `${PHOTODIR}/library/<storage_label>/YYYY/MM/<filename>`. Those two fields are locked read-only in Immich's UI: set `IMMICH_CONFIG_STORAGE_TEMPLATE_ENABLED=false` in `.env` to disable, customize the template via `docker-compose.override.yml`, or run Immich's **Storage Template Migration** job to move any pre-existing uploads out of `${PHOTODIR}/upload/`. During `./mediabox.sh` setup (before stopping containers), `mediabox.py` asks whether to import an existing photo directory into Immich after startup (validating upfront that the source does not overlap `PHOTODIR`, `IMMICH_EXTERNAL_PHOTODIR`, or the Mediabox repo). Before uploading read-only via ephemeral `ghcr.io/immich-app/immich-cli:latest`, `mediabox.py` checks your Immich account and offers to set a **Storage Label** if none is configured (never overwriting an existing label), then revokes the temporary upload API key afterwards. You can also run the same import anytime without stopping containers:

  ```bash
  ./mediabox.sh --import-immich /path/to/existing/photos
  ```

- **Phone backup & laptop mirror**: Use the Immich mobile app for automatic phone backups into the managed library. To mirror originals to a laptop (for example with Syncthing), sync `${PHOTODIR}/library/<storage_label>` as **Send-Only on the NAS → Receive-Only on the laptop** — never run two-way file sync against Immich's managed directory.
- **Hardware transcoding**: When a `/dev/dri/renderD*` node and the host `render`/`video` groups exist, `mediabox.py` activates `docker-compose.vaapi.yml` via `COMPOSE_FILE` in `.env` (preserving any custom `COMPOSE_FILE` or `docker-compose.override.yml`) to pass `/dev/dri` into `immich-server` and enable VAAPI transcoding and decoding (`IMMICH_CONFIG_FFMPEG_ACCEL=vaapi`, `IMMICH_CONFIG_FFMPEG_ACCEL_DECODE=true`). On hosts without a render node, `mediabox.py` omits `docker-compose.vaapi.yml` (omitting `COMPOSE_FILE` when no other overlay or custom entry is active) and falls back to CPU transcoding; on hosts whose render node lacks VAAPI support (for example NVIDIA), set `IMMICH_CONFIG_FFMPEG_ACCEL=disabled` and `IMMICH_CONFIG_FFMPEG_ACCEL_DECODE=false` in `.env`.
- **Upgrades**: `immich-server` and `immich-machine-learning` are pinned to `${IMMICH_VERSION:-v4}` and excluded from WUD auto-recreate (along with `immich-postgres` and `immich-redis`) so server and ML stay version-matched and you can review [Immich release notes](https://github.com/immich-app/immich/releases) before upgrading:

  ```bash
  docker compose pull immich-server immich-machine-learning && docker compose up -d immich-server immich-machine-learning
  ```

## Upgrading

1.  Pull the latest repository changes with `git pull` (`mediabox.py` does not self-update Git).
2.  Run `./mediabox.sh` (or `./mediabox.py`) as the same non-root user.
3.  Confirm or update your existing media paths, PIA credentials, and VPN region when prompted. `mediabox.py` backs up `.env` to `historical/env_files/` (`chmod 600`), preserves `APP_KEY` and any extra `.env` keys (such as FlareSolverr's `LOG_LEVEL`), and keeps existing generated secrets intact.

Notes for upgrades:

- **Homepage configs**: `mediabox.py` 3-way merges `prep/*.yaml` updates into `homepage/*.yaml` against saved baselines in `homepage/.base/`. On a first upgrade without a baseline, `mediabox.py` leaves live `homepage/*.yaml` files untouched, writes `homepage/<file>.new` for review (`diff -u homepage/<file> homepage/<file>.new`), and seeds `homepage/.base/<file>` so future updates merge automatically. Merge conflicts likewise leave live files and `.base/` untouched and write `.new`.
- **Upgrading from older checkouts**:
  - If `plex-meta-manager/config.yml` was tracked in Git on your checkout, back it up before `git pull` and restore it as an untracked file afterwards.
  - When upgrading from legacy `delugevpn`/`sabnzbdvpn` images, `mediabox.py` stops and removes retired containers while keeping `./delugevpn/config` and `./sabnzbdvpn/config` in place; remove any obsolete OpenVPN files `mediabox.py` reports once Gluetun is confirmed working.

## Development & CI

Repository checks (Python unit tests + `lib/` coverage, Ruff lint/format, Mypy type checking, ShellCheck on the shell shims, YAML syntax, and `docker compose config -q`) run via [Dagger](https://dagger.io/) v1.0.0 both locally and in GitHub Actions (`.github/workflows/ci.yml`):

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
