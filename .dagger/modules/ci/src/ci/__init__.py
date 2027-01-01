from __future__ import annotations

from dagger import check, function, object_type
from dagger_clients.core import Container, Directory, Workspace, core

PYTHON_IMAGE = "python:3.12-slim"
SHELLCHECK_IMAGE = "docker.io/koalaman/shellcheck-alpine:stable"
DOCKER_CLI_IMAGE = "docker:28-cli"
GITLEAKS_IMAGE = "ghcr.io/gitleaks/gitleaks:latest"

_SHIM_SCRIPTS = ["mediabox.sh", "change_vpn.sh"]


@object_type
class Ci:
    """Mediabox-specific CI checks not covered by official Dagger modules."""

    source: Directory
    secret_scan_source: Directory

    @classmethod
    def create(cls, ws: Workspace) -> Ci:
        return cls(
            source=ws.directory(
                "/",
                exclude=[
                    ".dagger",
                    "**/.dagger",
                    ".git",
                    "**/.git",
                    "**/__pycache__",
                    "reviews",
                ],
                gitignore=True,
            ),
            # Include tracked .dagger/ files in secret_scan while preserving gitignore=True
            # so local runs never upload live gitignored .env secrets into the Dagger engine.
            secret_scan_source=ws.directory(
                "/",
                exclude=[
                    ".git",
                    "**/.git",
                    "**/__pycache__",
                    "reviews",
                ],
                gitignore=True,
            ),
        )

    @function
    def python_env(self) -> Container:
        """Python 3.12 container with CI tooling (coverage, mypy, pyyaml) for Mediabox checks."""
        pip_cache = core().cache_volume("mediabox-ci-pip-cache")
        return (
            core()
            .container()
            .from_(PYTHON_IMAGE)
            .with_exec(
                [
                    "sh",
                    "-ec",
                    (
                        "apt-get update -qq && "
                        "apt-get install -y -qq --no-install-recommends git && "
                        "rm -rf /var/lib/apt/lists/*"
                    ),
                ]
            )
            .with_mounted_cache("/root/.cache/pip", pip_cache)
            .with_exec(
                [
                    "pip",
                    "install",
                    "--quiet",
                    "coverage>=7.6,<8",
                    "mypy>=1.14,<2",
                    "pyyaml>=6.0,<7",
                ]
            )
            .with_exec(["useradd", "-m", "ci"])
            .with_directory("/src", self.source)
            .with_workdir("/src")
        )

    @check
    @function
    async def tests(self) -> None:
        """Compile Python scripts, run unit tests as non-root, and enforce 80%+ coverage."""
        await (
            self.python_env()
            .with_user("ci")
            .with_env_variable("COVERAGE_FILE", "/tmp/.coverage")
            .with_env_variable("PYTHONPYCACHEPREFIX", "/tmp/pycache")
            .with_exec(
                [
                    "sh",
                    "-ec",
                    (
                        "python3 -m py_compile mediabox.py change_vpn.py setup_syncthing_client.py "
                        "lib/*.py tests/*.py && "
                        "coverage run --source=lib,mediabox,change_vpn,setup_syncthing_client "
                        "-m unittest discover -s tests -v && "
                        "coverage report -m --fail-under=80"
                    ),
                ]
            )
            .sync()
        )

    @check
    @function
    async def typecheck(self) -> None:
        """Run Mypy static type analysis on Mediabox Python scripts and libraries."""
        await (
            self.python_env()
            .with_exec(
                [
                    "mypy",
                    "--python-version=3.12",
                    "--disallow-untyped-defs",
                    "--check-untyped-defs",
                    "--warn-redundant-casts",
                    "--warn-unused-ignores",
                    "--no-implicit-optional",
                    "mediabox.py",
                    "change_vpn.py",
                    "setup_syncthing_client.py",
                    "lib",
                ]
            )
            .sync()
        )

    @check
    @function
    async def shellcheck(self) -> None:
        """Validate Bash syntax and run ShellCheck on the thin shell shims."""
        await self.python_env().with_exec(["bash", "-n", *_SHIM_SCRIPTS]).sync()
        await (
            core()
            .container()
            .from_(SHELLCHECK_IMAGE)
            .with_directory("/src", self.source)
            .with_workdir("/src")
            .with_exec(["shellcheck", "-x", *_SHIM_SCRIPTS])
            .sync()
        )

    @check
    @function
    async def secret_scan(self) -> None:
        """Scan non-gitignored working-tree files (including .dagger/) for leaked secrets."""
        await (
            core()
            .container()
            .from_(GITLEAKS_IMAGE)
            .with_directory("/src", self.secret_scan_source)
            .with_workdir("/src")
            .with_exec(["gitleaks", "dir", "/src", "--no-banner", "--redact", "--verbose"])
            .sync()
        )

    @check
    @function
    async def yaml_and_compose(self) -> None:
        """Parse all repository YAML files and validate docker-compose.yml."""
        await (
            self.python_env()
            .with_exec(
                [
                    "python3",
                    "-c",
                    (
                        "import glob, yaml\n"
                        "files = ['docker-compose.yml', 'docker-compose.vaapi.yml', "
                        "'docker-compose.immich-external.yml', "
                        "'docker-compose.unified-media.yml', "
                        "'docker-compose.backrest-repos.yml', "
                        "*glob.glob('prep/*.yaml'), "
                        "*glob.glob('plex-meta-manager/*.yml'), "
                        "'plex-meta-manager/config.yml.template']\n"
                        "for p in files:\n"
                        "    with open(p, encoding='utf-8') as f:\n"
                        "        yaml.safe_load(f)\n"
                        "print(f'Parsed {len(files)} YAML files OK')\n"
                    ),
                ]
            )
            .sync()
        )
        await (
            core()
            .container()
            .from_(DOCKER_CLI_IMAGE)
            .with_directory("/src", self.source)
            .with_workdir("/src")
            .with_exec(
                [
                    "sh",
                    "-ec",
                    (
                        "mkdir -p beszel wud gluetun homepage immich recyclarr && "
                        "touch beszel/.env wud/.env gluetun/.env gluetun/deluge.env "
                        "homepage/.env immich/.env recyclarr/.env && "
                        "cat <<'EOF' > /tmp/mediabox.env\n"
                        "HOSTNAME=mediabox-ci\n"
                        "IP_ADDRESS=192.168.1.10\n"
                        "PUID=1000\n"
                        "PGID=1000\n"
                        "DOCKERGRP=999\n"
                        "RENDERGRP=109\n"
                        "VIDEOGRP=44\n"
                        "DLDIR=/tmp/dl\n"
                        "TVDIR=/tmp/tv\n"
                        "MISCDIR=/tmp/misc\n"
                        "MOVIEDIR=/tmp/movies\n"
                        "MUSICDIR=/tmp/music\n"
                        "BOOKDIR=/tmp/books\n"
                        "PODCASTDIR=/tmp/podcasts\n"
                        "PHOTODIR=/tmp/photos\n"
                        "IMMICH_EXTERNAL_PHOTODIR=/tmp/external-photos\n"
                        "MEDIAROOT=/tmp/media-root\n"
                        "BACKREST_REPOS_DIR=/tmp/backrest-repos\n"
                        "PIAUNAME=p0000000\n"
                        "PIAPASS=placeholder\n"
                        "CIDR_ADDRESS=192.168.1.0/24\n"
                        "TZ=UTC\n"
                        "PMSTOKEN=\n"
                        "VPN_REGION=AU Sydney\n"
                        "APP_KEY=base64:placeholder==\n"
                        "EOF\n"
                        "docker compose --env-file /tmp/mediabox.env config -q && "
                        "docker compose -f docker-compose.yml -f docker-compose.vaapi.yml "
                        "-f docker-compose.immich-external.yml "
                        "-f docker-compose.unified-media.yml "
                        "-f docker-compose.backrest-repos.yml "
                        "--env-file /tmp/mediabox.env config -q && "
                        "sed -e 's/^RENDERGRP=.*/RENDERGRP=/' -e 's/^VIDEOGRP=.*/VIDEOGRP=/' "
                        "/tmp/mediabox.env > /tmp/mediabox-no-gpu.env && "
                        "docker compose -f docker-compose.yml "
                        "--env-file /tmp/mediabox-no-gpu.env config -q"
                    ),
                ]
            )
            .sync()
        )
