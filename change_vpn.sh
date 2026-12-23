#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v python3 > /dev/null 2>&1; then
    echo "Python 3 is required. Install python3 with your package manager and try again." >&2
    exit 1
fi

exec python3 "$SCRIPT_DIR/change_vpn.py" "$@"
