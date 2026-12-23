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
*   [Speedtest - Tracker](https://github.com/henrywhitaker3/Speedtest-Tracker)
*   [Tautulli Plex Media Server monitor](https://github.com/tautulli/tautulli)

## Prerequisites

*   [Ubuntu Server 24.04+](https://ubuntu.com/download/server) (includes Python 3.12+)
*   [VPN account from Private Internet Access](https://www.privateinternetaccess.com/) (see the [Gluetun wiki](https://github.com/qdm12/gluetun-wiki) if you want to use a different VPN provider)
*   [Git](https://git-scm.com/)
*   [Python 3](https://www.python.org/) (standard library only; included with Ubuntu Server 24.04+)
*   [Docker Engine](https://docs.docker.com/engine/install/ubuntu/)
*   [Docker Compose plugin](https://docs.docker.com/compose/install/linux/)

### **PLEASE NOTE**

`mediabox.py` uses the modern `docker compose` command and requires the Docker Compose plugin. The script does not install or update Docker components; update Docker Engine and Compose through the system package manager.

### Installation

Follow Docker's official instructions to install [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/) and the [Docker Compose plugin](https://docs.docker.com/compose/install/linux/). If Docker is already installed, follow Docker's instructions for resolving conflicting packages instead of removing packages blindly.

Install Git, curl, and Python 3 (if not already present), then verify the Compose plugin:

```bash
sudo apt update
sudo apt install curl git python3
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

4.  Configure Kometa in `plex-meta-manager/config.yml` (`mediabox.py` renders it from `plex-meta-manager/config.yml.template` with your LAN IP and optional hidden token prompts when `config.yml` is missing, and never overwrites it; `config.yml` is gitignored so live tokens never conflict with `git pull`), or use Kometa Quickstart at `http://<IP_ADDRESS>:7171`. See the [Kometa Quickstart guide](https://kometa.wiki/en/latest/kometa/scripts/quickstart/) for setup details.

5.  Run `./mediabox.sh` (or `./mediabox.py`) as the non-root account that owns the checkout and has Docker access. Do not run it with `sudo`; `mediabox.py` exits if run as root. Containers run with the `mediabox` account's UID/GID.

6.  To upgrade Mediabox, pull updates with `git pull` and then run `./mediabox.sh` (or `./mediabox.py`) again as the same non-root account.

### Setup prompts

On first setup, the script prompts for:

1.  Your Private Internet Access credentials
    *   **username**
    *   **password**

2.  The version of Plex you want to run
    *   **latest**
    *   **public**
    *   **plexpass**

    Note: If you choose plexpass as your version you may optionally specify CLAIM_TOKEN - you can get your claim token by logging in at [plex.tv/claim](https://www.plex.tv/claim)

3.  Paths for downloads, TV, miscellaneous files, movies, music, books, and podcasts. Press Enter to use directories created under the repository.

4.  A PIA region that supports port forwarding (for Gluetun).

5.  A username and password for the Deluge daemon.

During upgrades, the script asks whether to keep the configured media paths, Plex release, PIA credentials, and PIA VPN region.

Upon completion, the script launches the Mediabox containers.

Portainer CE is included. Set an administrator password on first login.

## Day One Stuff

Once it is up and running, some configuration is required

### Homepage

Homepage widget API keys and passwords are stored in `homepage/.env` (`chmod 600`, gitignored) using `HOMEPAGE_VAR_*` variables referenced by `prep/services.yaml`. `mediabox.py` creates a starter `homepage/.env` on first run and never rotates existing entries. Note that `HOMEPAGE_VAR_DELUGE_PASSWORD` is the Deluge **Web UI** password (not necessarily the Deluge daemon RPC password). After editing `homepage/.env`, restart Homepage with `docker compose restart homepage`.

On upgrades, `mediabox.py` merges updates from `prep/*.yaml` into `homepage/*.yaml` via 3-way merge against saved baselines in `homepage/.base/`. On a first upgrade without a baseline, `mediabox.py` leaves the live `homepage/*.yaml` untouched, writes `homepage/<file>.new` for review (`diff -u homepage/<file> homepage/<file>.new`), and seeds `homepage/.base/<file>` so later upstream updates 3-way merge automatically. On a merge conflict, `mediabox.py` leaves the live file and baseline untouched and writes `homepage/<file>.new` for review. See the [Homepage widget documentation](https://gethomepage.dev/widgets/) for details.

### Gluetun

Deluge and SABnzbd share Gluetun's network namespace (`network_mode: service:gluetun`), reusing `./delugevpn/config` and `./sabnzbdvpn/config` so existing setups upgrade in place.

- **HTTP proxy**: available on `http://<IP_ADDRESS>:8118` with generated credentials in `gluetun/.env` (`HTTPPROXY_USER` and `HTTPPROXY_PASSWORD`).
- **Port forwarding**: Gluetun requests a PIA forwarded port and exposes its authenticated HTTP control server only on `127.0.0.1:8000` inside the shared VPN namespace, restricted to read-only status/port-forward routes in `gluetun/auth/config.toml`; `deluge` syncs the port automatically using `gluetun/deluge.env`.
- **Changing regions**: run `./change_vpn.sh` (or `./change_vpn.py`) to pick a new PIA region and recreate `gluetun`, `deluge`, and `sabnzbd` together.
- **Updating or restarting Gluetun**: WUD watches `gluetun` for updates but skips auto-recreating it so `deluge` and `sabnzbd` are not orphaned on a dead network namespace. If `gluetun` is updated, crashes, or is restarted on its own, recreate all three together so the downloaders reattach cleanly:

  ```bash
  docker compose pull gluetun && docker compose up -d --force-recreate gluetun deluge sabnzbd
  ```

### WUD

WUD checks container images every six hours and automatically updates Compose-managed containers. It backs up changes to `docker-compose.yml.back` and removes unused old images after successful updates. Open the dashboard at `http://<IP_ADDRESS>:3000`; the initial username is `admin`, and the generated password is stored in `wud/.env`. Keep the dashboard on a trusted network.

### Kometa Quickstart

Kometa Quickstart is available at `http://<IP_ADDRESS>:7171`. Its application data is stored in `kometa-quickstart/`; the existing Kometa configuration is mounted at `/kometa-config`. To work with the configuration used by the Kometa container, choose Quickstart's external/containerized config mode and set its config path to `/kometa-config`. Kometa continues to run in its separate container. Keep port 7171 on a trusted network; do not expose it directly to the internet.

When upgrading an older checkout where `plex-meta-manager/config.yml` was previously tracked in Git, back up your live `plex-meta-manager/config.yml` before `git pull`, then restore it as an untracked file afterwards.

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
