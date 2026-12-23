#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/vpn.sh
source "$SCRIPT_DIR/lib/vpn.sh"

# Check that script was run not as root or with sudo
if [ "$EUID" -eq 0 ]; then
    echo "Please do not run this script as root or using sudo"
    exit 1
fi

if [ ! -f .env ]; then
    echo "No .env file found. Run ./mediabox.sh first."
    exit 1
fi

if [ ! -f gluetun/.env ] || [ ! -f gluetun/deluge.env ] || [ ! -f gluetun/auth/config.toml ]; then
    echo "Gluetun is not initialised yet. Run ./mediabox.sh first."
    exit 1
fi

if ! docker compose version > /dev/null 2>&1; then
    echo "The Docker Compose plugin is required. Install it with your package manager and try again."
    exit 1
fi

# Prompt before modifying .env or stopping containers so cancelling is a no-op.
vpnregion="$(select_vpn_region)" || {
    echo "VPN region change cancelled."
    exit 0
}

set_env_var .env VPN_REGION "$vpnregion" || exit 1
remove_env_var .env VPN_REMOTE || exit 1

# Recreate gluetun together with deluge and sabnzbd so both downloaders attach
# to gluetun's new network namespace with the updated VPN_REGION.
docker compose up -d --force-recreate gluetun deluge sabnzbd
