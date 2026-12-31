"""Gluetun credentials, PIA WireGuard provisioning, region selection, and file waits."""

from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TextIO

from lib import env as env_lib
from lib.system import write_secret_file

PIA_SERVER_LIST_URL = "https://serverlist.piaservers.net/vpninfo/servers/v6"
PIA_TOKEN_URL = "https://www.privateinternetaccess.com/api/client/v2/token"  # noqa: S105
# Public PIA API root CA from pia-foss/manual-connections (MIT-licensed), pinned below.
PIA_CA_PATH = Path(__file__).resolve().parent / "ca.rsa.4096.crt"
PIA_CA_SHA256 = "1fd25658456eab3041fba77ccd398ab8124edcc1b8b2fc1d55fdf6b1bbfc9d70"
PIA_WIREGUARD_ENV_KEYS = (
    "SERVER_NAMES",
    "WIREGUARD_ENDPOINT_IP",
    "WIREGUARD_ENDPOINT_PORT",
    "WIREGUARD_PUBLIC_KEY",
    "WIREGUARD_PRIVATE_KEY",
    "WIREGUARD_ADDRESSES",
)
_PIA_WG_REGION_MARKER = "# PIA_WG_REGION="
MAX_REGISTRATION_ATTEMPTS = 5

# Curated Gluetun PIA SERVER_REGIONS verified with port_forward=true via
# `qmcgaw/gluetun format-servers -private-internet-access -format json`.
PIA_PF_REGIONS: tuple[str, ...] = (
    "AU Adelaide",
    "AU Sydney",
    "AU Melbourne",
    "AU Perth",
    "AU Brisbane",
    "New Zealand",
    "Singapore",
    "JP Tokyo",
    "CA Toronto",
    "CA Montreal",
    "CA Vancouver",
    "Switzerland",
    "Netherlands",
    "DE Berlin",
    "DE Frankfurt",
    "SE Stockholm",
    "UK London",
    "UK Manchester",
)

_UNSAFE_REGION_CHARS = set("#$'\"`")


def ensure_gluetun_env(gluetun_dir: Path = Path("gluetun")) -> None:
    """Ensure matching Gluetun HTTP proxy and read-only control-server credentials exist.

    Preserves complete existing sets without rotating credentials and restores
    permissions (700 on auth/, 600 on the 3 secret files). Fails on partial or
    non-regular targets and cleans up newly created files on write errors.
    """
    env_file = gluetun_dir / ".env"
    deluge_env_file = gluetun_dir / "deluge.env"
    auth_dir = gluetun_dir / "auth"
    auth_config_file = auth_dir / "config.toml"
    targets = (env_file, deluge_env_file, auth_config_file)

    for target in targets:
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise RuntimeError(f"{target} exists and is not a regular file.")

    # All three files share generated credentials (deluge.env and auth/config.toml share
    # ctrl_pass); fail on partial state rather than silently desyncing auth.
    existing_count = sum(1 for target in targets if target.is_file())
    if existing_count == len(targets):
        os.chmod(auth_dir, 0o700)
        for target in targets:
            os.chmod(target, 0o600)
        return

    if existing_count > 0:
        raise RuntimeError(
            f"Partial Gluetun credential state in {gluetun_dir}. "
            f"Expected all or none of: {env_file}, {deluge_env_file}, {auth_config_file}. "
            "Restore missing files or remove the remaining ones so credentials stay in sync."
        )

    auth_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(auth_dir, 0o700)

    ctrl_pass = secrets.token_hex(32)
    proxy_pass = secrets.token_hex(32)

    env_content = f"HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD={proxy_pass}\n"
    deluge_content = (
        f"GLUETUN_CONTROL_SERVER_USERNAME=gluetun\nGLUETUN_CONTROL_SERVER_PASSWORD={ctrl_pass}\n"
    )
    # Minimal read-only routes required by binhex/arch-deluge's Gluetun port-forwarding hook.
    toml_content = (
        "[[roles]]\n"
        'name = "deluge-portforward"\n'
        "routes = [\n"
        '    "GET /v1/portforward",\n'
        '    "GET /v1/publicip/ip",\n'
        '    "GET /v1/vpn/status"\n'
        "]\n"
        'auth = "basic"\n'
        'username = "gluetun"\n'
        f'password = "{ctrl_pass}"\n'
    )

    written: list[Path] = []
    try:
        for path, content in (
            (env_file, env_content),
            (deluge_env_file, deluge_content),
            (auth_config_file, toml_content),
        ):
            write_secret_file(path, content, mode=0o600)
            written.append(path)
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        raise


def is_valid_wireguard_region(region: str) -> bool:
    """Return whether region is a single dotenv-safe PIA region name for WireGuard."""
    return (
        bool(region) and "," not in region and not any(ch in _UNSAFE_REGION_CHARS for ch in region)
    )


def pia_wireguard_config_matches(gluetun_dir: Path, region: str) -> bool:
    """Return whether gluetun/.env contains a complete PIA WireGuard config for region."""
    env_file = gluetun_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")
    if not env_file.is_file():
        return False

    lines = env_file.read_text(encoding="utf-8").splitlines()
    configured_region = next(
        (
            line[len(_PIA_WG_REGION_MARKER) :]
            for line in lines
            if line.startswith(_PIA_WG_REGION_MARKER)
        ),
        None,
    )
    return configured_region == region and all(
        env_lib.read_env_var(env_file, key) for key in PIA_WIREGUARD_ENV_KEYS
    )


def _fetch_pia_server_list() -> dict[str, object]:
    """Fetch PIA's public endpoint list without exposing account credentials."""
    try:
        with urllib.request.urlopen(PIA_SERVER_LIST_URL, timeout=20) as response:
            server_list = json.loads(response.read().splitlines()[0])
    except (IndexError, OSError, ValueError):
        raise RuntimeError("Could not retrieve PIA's VPN server list.") from None
    if not isinstance(server_list, dict):
        raise RuntimeError("PIA returned an invalid VPN server list.")
    return server_list


def _select_pia_wireguard_servers(
    server_list: dict[str, object],
    region: str,
) -> list[dict[str, str]]:
    """Return PIA WireGuard endpoints sharing a name with a PF-capable OpenVPN server."""
    regions = server_list.get("regions")
    if not isinstance(regions, list):
        raise RuntimeError("PIA returned an invalid VPN server list.")

    matching_regions = [
        item for item in regions if isinstance(item, dict) and item.get("name") == region
    ]
    if len(matching_regions) != 1:
        raise RuntimeError(f"PIA does not have a unique server-list entry for {region!r}.")
    region_data = matching_regions[0]
    if region_data.get("port_forward") is not True:
        raise RuntimeError(f"PIA region {region!r} does not support port forwarding.")

    servers = region_data.get("servers")
    if not isinstance(servers, dict):
        raise RuntimeError(f"PIA returned invalid server data for {region!r}.")
    wireguard_servers = servers.get("wg")
    openvpn_servers = servers.get("ovpnudp")
    if not isinstance(wireguard_servers, list) or not isinstance(openvpn_servers, list):
        raise RuntimeError(f"PIA returned incomplete server data for {region!r}.")

    openvpn_names = {
        item.get("cn")
        for item in openvpn_servers
        if isinstance(item, dict) and isinstance(item.get("cn"), str)
    }
    candidates: list[dict[str, str]] = []
    for item in wireguard_servers:
        if not isinstance(item, dict):
            continue
        hostname = item.get("cn")
        address = item.get("ip")
        if not isinstance(hostname, str) or hostname not in openvpn_names:
            continue
        if not isinstance(address, str):
            continue
        try:
            ip = ipaddress.IPv4Address(address)
        except ipaddress.AddressValueError:
            continue
        candidates.append({"ip": str(ip), "cn": hostname})

    if not candidates:
        raise RuntimeError(
            f"PIA has no matching WireGuard and port-forward-capable server in {region!r}."
        )
    return candidates


def _select_pia_wireguard_server(
    server_list: dict[str, object],
    region: str,
) -> dict[str, str]:
    """Select the first PIA WireGuard endpoint matching a PF-capable OpenVPN server."""
    return _select_pia_wireguard_servers(server_list, region)[0]


def _generate_wireguard_keypair() -> tuple[str, str]:
    """Generate a PIA-compatible X25519 keypair with the installed OpenSSL command."""
    try:
        private_pem = subprocess.run(
            ["openssl", "genpkey", "-algorithm", "X25519"],
            capture_output=True,
            check=True,
        ).stdout
        private_der = subprocess.run(
            ["openssl", "pkey", "-inform", "PEM", "-in", "/dev/stdin", "-outform", "DER"],
            input=private_pem,
            capture_output=True,
            check=True,
        ).stdout
        public_der = subprocess.run(
            [
                "openssl",
                "pkey",
                "-inform",
                "PEM",
                "-in",
                "/dev/stdin",
                "-pubout",
                "-outform",
                "DER",
            ],
            input=private_pem,
            capture_output=True,
            check=True,
        ).stdout
    except FileNotFoundError:
        raise RuntimeError("The OpenSSL command is required to provision PIA WireGuard.") from None
    except subprocess.CalledProcessError:
        raise RuntimeError("OpenSSL could not generate a PIA WireGuard keypair.") from None

    if len(private_der) < 32 or len(public_der) < 32:
        raise RuntimeError("OpenSSL returned an invalid PIA WireGuard keypair.")
    return (
        base64.b64encode(private_der[-32:]).decode("ascii"),
        base64.b64encode(public_der[-32:]).decode("ascii"),
    )


def _get_pia_token(username: str, password: str) -> str:
    """Authenticate to PIA's official API and return its short-lived access token."""
    token: str | None = None
    retryable_statuses = {403, 429, 500, 502, 503, 504}
    for attempt in range(2):
        boundary = "----mediabox" + secrets.token_hex(16)
        body = bytearray()
        for field, value in (("username", username), ("password", password)):
            body.extend(f"--{boundary}\r\n".encode("ascii"))
            body.extend(f'Content-Disposition: form-data; name="{field}"\r\n\r\n'.encode("ascii"))
            body.extend(value.encode("utf-8"))
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("ascii"))
        request = urllib.request.Request(
            PIA_TOKEN_URL,
            data=bytes(body),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                # Override Python-urllib's default User-Agent to match PIA's curl-based
                # manual-connections scripts and avoid WAF 403 rejections.
                "User-Agent": "curl/8.5.0",
            },
            method="POST",
        )
        try:
            # PIA_TOKEN_URL is a hardcoded HTTPS endpoint constant.
            with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
                result = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if attempt == 0 and status in retryable_statuses:
                time.sleep(1)
                continue
            raise RuntimeError(f"PIA authentication failed (HTTP {status}).") from None
        except (OSError, ValueError):
            raise RuntimeError("Could not authenticate with PIA's API.") from None

        if isinstance(result, dict) and isinstance(result.get("token"), str):
            token = result["token"]
            break

    if not token:
        raise RuntimeError("PIA did not return an authentication token.")
    return token


def _load_pia_ca_certificate(ca_path: Path = PIA_CA_PATH) -> str:
    """Load the bundled PIA API trust anchor and verify its pinned SHA-256 fingerprint."""
    try:
        pem = ca_path.read_text(encoding="ascii")
        der = ssl.PEM_cert_to_DER_cert(pem)
    except (OSError, UnicodeDecodeError, ValueError):
        raise RuntimeError("Could not read PIA's WireGuard API certificate.") from None
    if hashlib.sha256(der).hexdigest() != PIA_CA_SHA256:
        raise RuntimeError("PIA's WireGuard API certificate fingerprint changed.")
    return pem


class _PinnedPiaHTTPSConnection(http.client.HTTPSConnection):
    """Verify PIA's TLS hostname while connecting to its published server IP."""

    def __init__(self, hostname: str, address: str, context: ssl.SSLContext) -> None:
        super().__init__(hostname, 1337, timeout=20.0, context=context)
        self._hostname = hostname
        self._address = address
        self._tls_context = context

    def connect(self) -> None:
        """Open a verified TLS connection to PIA's selected endpoint."""
        sock = socket.create_connection((self._address, self.port), timeout=20.0)
        try:
            self.sock = self._tls_context.wrap_socket(sock, server_hostname=self._hostname)
        except OSError:
            sock.close()
            raise


def _register_pia_wireguard_key(
    server: dict[str, str],
    token: str,
    public_key: str,
) -> dict[str, object]:
    """Register the public key with the selected PIA endpoint over verified TLS."""
    context = ssl.create_default_context(cadata=_load_pia_ca_certificate())
    connection = _PinnedPiaHTTPSConnection(server["cn"], server["ip"], context)
    query = urllib.parse.urlencode({"pt": token, "pubkey": public_key})
    try:
        connection.request("GET", f"/addKey?{query}")
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"PIA WireGuard registration failed (HTTP {response.status}).")
        result = json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError):
        raise RuntimeError("Could not register the WireGuard key with PIA.") from None
    finally:
        connection.close()
    if not isinstance(result, dict) or result.get("status") != "OK":
        raise RuntimeError("PIA rejected the WireGuard key registration.")
    return result


def _write_pia_wireguard_env(
    env_file: Path,
    region: str,
    values: dict[str, str],
) -> None:
    """Atomically update Gluetun's WireGuard settings while preserving proxy credentials."""
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")
    if not env_file.is_file():
        raise RuntimeError(f"{env_file} is missing; initialize Gluetun credentials first.")

    updated: list[str] = []
    written: set[str] = set()
    marker_written = False
    marker = f"{_PIA_WG_REGION_MARKER}{region}"
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(_PIA_WG_REGION_MARKER):
            if not marker_written:
                updated.append(marker)
                marker_written = True
            continue
        key = (
            line.split("=", 1)[0].strip()
            if "=" in line and not line.lstrip().startswith("#")
            else ""
        )
        if key in values:
            if key not in written:
                updated.append(env_lib.format_env_line(key, values[key]))
                written.add(key)
            continue
        updated.append(line)

    if not marker_written:
        updated.insert(0, marker)
    for key, value in values.items():
        if key not in written:
            updated.append(env_lib.format_env_line(key, value))
    env_lib.write_env_lines(env_file, updated)


def _parse_pia_wireguard_registration(result: dict[str, object]) -> tuple[str, str, str]:
    """Validate PIA's /addKey response and return (peer_interface, server_key, port)."""
    peer_ip = result.get("peer_ip")
    server_key = result.get("server_key")
    server_port = result.get("server_port")
    if not isinstance(peer_ip, str) or not isinstance(server_key, str):
        raise RuntimeError("PIA omitted required WireGuard settings.")
    if isinstance(server_port, bool) or not isinstance(server_port, (int, str)):
        raise RuntimeError("PIA returned invalid WireGuard settings.")
    try:
        peer_interface = ipaddress.ip_interface(peer_ip if "/" in peer_ip else f"{peer_ip}/32")
        decoded_server_key = base64.b64decode(server_key, validate=True)
        port = int(server_port)
    except (ValueError, TypeError):
        raise RuntimeError("PIA returned invalid WireGuard settings.") from None
    if (
        not isinstance(peer_interface.ip, ipaddress.IPv4Address)
        or len(decoded_server_key) != 32
        or not 1 <= port <= 65535
    ):
        raise RuntimeError("PIA returned invalid WireGuard settings.")
    return str(peer_interface), server_key, str(port)


def configure_pia_wireguard(
    gluetun_dir: Path,
    pia_username: str,
    pia_password: str,
    region: str,
) -> None:
    """Register and securely persist a PIA WireGuard endpoint for one port-forward region."""
    if not pia_username or not pia_password:
        raise RuntimeError("PIA username and password are required to configure WireGuard.")
    if not is_valid_wireguard_region(region):
        raise ValueError("Select one safe PIA region at a time for WireGuard.")
    env_file = gluetun_dir / ".env"
    if env_file.is_symlink() or (env_file.exists() and not env_file.is_file()):
        raise RuntimeError(f"{env_file} exists and is not a regular file.")
    if not env_file.is_file():
        raise RuntimeError(f"{env_file} is missing; initialize Gluetun credentials first.")
    if not os.access(gluetun_dir, os.W_OK | os.X_OK):
        raise RuntimeError(f"Cannot write PIA WireGuard settings to {env_file.parent}.")

    servers = _select_pia_wireguard_servers(_fetch_pia_server_list(), region)
    current_server = env_lib.read_env_var(env_file, "SERVER_NAMES")
    if current_server and len(servers) > 1:
        # Try other gateways in the region first so a refresh moves off a stalled peer.
        preferred = [s for s in servers if s["cn"] != current_server]
        fallback = [s for s in servers if s["cn"] == current_server]
        if preferred:
            servers = preferred + fallback

    private_key, public_key = _generate_wireguard_keypair()
    token = _get_pia_token(pia_username, pia_password)

    last_error: RuntimeError | None = None
    for server in servers[:MAX_REGISTRATION_ATTEMPTS]:
        try:
            result = _register_pia_wireguard_key(server, token, public_key)
            peer_interface, server_key, port = _parse_pia_wireguard_registration(result)
        except RuntimeError as exc:
            last_error = exc
            continue

        values = {
            "SERVER_NAMES": server["cn"],
            "WIREGUARD_ENDPOINT_IP": server["ip"],
            "WIREGUARD_ENDPOINT_PORT": port,
            "WIREGUARD_PUBLIC_KEY": server_key,
            "WIREGUARD_PRIVATE_KEY": private_key,
            "WIREGUARD_ADDRESSES": peer_interface,
        }
        _write_pia_wireguard_env(env_file, region, values)
        return

    raise (
        last_error
        if last_error is not None
        else RuntimeError("Could not register the WireGuard key with PIA.")
    )


def select_vpn_region(
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
) -> str | None:
    """Prompt for a single PIA region that supports port forwarding.

    Rejects dotenv-unsafe characters (#, $, quotes, backticks) and returns None
    if the user cancels ('c') or stdin reaches EOF.
    """
    inp = sys.stdin if input_stream is None else input_stream
    out = sys.stderr if output_stream is None else output_stream
    count = len(PIA_PF_REGIONS)

    out.write("Select a PIA region that supports port forwarding (for Gluetun):\n")
    for idx, region in enumerate(PIA_PF_REGIONS, start=1):
        out.write(f"  {idx:2d}) {region}\n")
    out.write(
        f"Enter a number (1-{count}), 'custom' for another single PIA region, or 'c' to cancel:\n"
    )

    while True:
        out.write("> ")
        out.flush()
        raw = inp.readline()
        if raw == "":
            return None
        choice = raw.strip()

        if choice.lower() == "c":
            return None

        if choice == "custom":
            out.write(
                "Enter one PIA region name (e.g. Switzerland; do not enter a comma-separated list): "
            )
            out.flush()
            raw_custom = inp.readline()
            if raw_custom == "":
                return None
            custom_region = raw_custom.strip()
            if not custom_region:
                out.write("Region cannot be empty.\n")
                continue
            if "," in custom_region:
                out.write("Enter one PIA region at a time for WireGuard.\n")
                continue
            if any(ch in _UNSAFE_REGION_CHARS for ch in custom_region):
                out.write("Region cannot contain #, $, quotes, or backticks.\n")
                continue
            return custom_region

        if choice.isascii() and choice.isdigit():
            # int(..., 10) ensures leading zeros (08, 09, 010) parse as decimal.
            num = int(choice, 10)
            if 1 <= num <= count:
                return PIA_PF_REGIONS[num - 1]

        out.write(f"'{choice}' is not a valid option.\n")


def wait_for_file(
    path: Path,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> bool:
    """Poll until path exists as a regular file or timeout seconds elapse."""
    deadline = time.monotonic() + timeout
    while not path.is_file():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll_interval, remaining))
    return True
