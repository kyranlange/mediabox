#!/bin/bash

# Shared Gluetun VPN helper functions sourced by mediabox.sh and change_vpn.sh.
# Requires bash and openssl (for ensure_gluetun_env).

# Curated Gluetun PIA SERVER_REGIONS that support port forwarding (non-US).
PIA_PF_REGIONS=(
    "AU Adelaide"
    "AU Sydney"
    "AU Melbourne"
    "AU Perth"
    "AU Brisbane"
    "New Zealand"
    "Singapore"
    "Japan"
    "CA Toronto"
    "CA Montreal"
    "CA Vancouver"
    "Switzerland"
    "Netherlands"
    "Germany"
    "Sweden"
    "UK London"
    "UK Manchester"
)

# ensure_gluetun_env <gluetun_dir>
# Generates matching basic-auth credentials for Gluetun's loopback HTTP control
# server and authenticated HTTP proxy into <gluetun_dir>/.env and
# <gluetun_dir>/deluge.env with mode 600. Preserves existing pairs without
# rotating credentials; fails if only one file exists to prevent credential drift.
# Dependencies: openssl. Side-effects: creates <gluetun_dir> and both env files.
ensure_gluetun_env() {
    local gluetun_dir="${1:-gluetun}"
    local env_file="$gluetun_dir/.env"
    local deluge_env_file="$gluetun_dir/deluge.env"

    if [ -f "$env_file" ] && [ -f "$deluge_env_file" ]; then
        chmod 600 "$env_file" "$deluge_env_file" || {
            echo "Unable to secure $env_file and $deluge_env_file." >&2
            return 1
        }
        return 0
    fi

    if [ -f "$env_file" ] || [ -f "$deluge_env_file" ]; then
        echo "Error: only one of $env_file and $deluge_env_file exists." >&2
        echo "Restore the missing file or remove the remaining one so credentials stay in sync." >&2
        return 1
    fi

    if ! command -v openssl > /dev/null 2>&1; then
        echo "OpenSSL is required to generate Gluetun credentials." >&2
        return 1
    fi

    mkdir -p "$gluetun_dir" || return 1

    local ctrl_pass proxy_pass
    ctrl_pass="$(openssl rand -hex 32)" || return 1
    proxy_pass="$(openssl rand -hex 32)" || return 1

    # Write under umask 077 so generated secrets are never world-readable.
    (
        umask 077
        printf 'HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE={"auth":"basic","username":"gluetun","password":"%s"}\nHTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=%s\n' \
            "$ctrl_pass" "$proxy_pass" > "$env_file"
        printf 'GLUETUN_CONTROL_SERVER_USERNAME=gluetun\nGLUETUN_CONTROL_SERVER_PASSWORD=%s\n' \
            "$ctrl_pass" > "$deluge_env_file"
    ) || {
        echo "Unable to write Gluetun credentials in $gluetun_dir." >&2
        return 1
    }

    chmod 600 "$env_file" "$deluge_env_file" || {
        echo "Unable to secure $env_file and $deluge_env_file." >&2
        return 1
    }
}

# set_env_var <env_file> <key> <value>
# Replaces an existing KEY=... line or appends KEY=VALUE atomically without
# interpreting regex or delimiter characters in <value>.
# Side-effects: replaces <env_file> via a temp file in the same directory.
set_env_var() {
    local env_file="$1"
    local key="$2"
    local value="$3"
    local dir tmp_file line found=0

    dir="$(dirname "$env_file")"
    tmp_file="$(mktemp "$dir/.env.tmp.XXXXXX")" || return 1

    if [ -f "$env_file" ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            if [[ "$line" == "$key="* ]]; then
                if [ "$found" -eq 0 ]; then
                    printf '%s=%s\n' "$key" "$value" >> "$tmp_file"
                    found=1
                fi
            else
                printf '%s\n' "$line" >> "$tmp_file"
            fi
        done < "$env_file"
    fi

    if [ "$found" -eq 0 ]; then
        printf '%s=%s\n' "$key" "$value" >> "$tmp_file"
    fi

    if [ -f "$env_file" ]; then
        chmod --reference="$env_file" "$tmp_file" 2>/dev/null || true
    fi
    mv "$tmp_file" "$env_file"
}

# remove_env_var <env_file> <key>
# Removes all lines starting with KEY= from <env_file> atomically.
# Side-effects: replaces <env_file> via a temp file in the same directory.
remove_env_var() {
    local env_file="$1"
    local key="$2"
    local dir tmp_file line

    [ -f "$env_file" ] || return 0
    dir="$(dirname "$env_file")"
    tmp_file="$(mktemp "$dir/.env.tmp.XXXXXX")" || return 1

    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" != "$key="* ]]; then
            printf '%s\n' "$line" >> "$tmp_file"
        fi
    done < "$env_file"

    chmod --reference="$env_file" "$tmp_file" 2>/dev/null || true
    mv "$tmp_file" "$env_file"
}

# select_vpn_region
# Prompts on stderr for a PIA port-forwarding region from PIA_PF_REGIONS or a
# custom Gluetun SERVER_REGIONS value, and prints the selection to stdout.
# Returns 1 with empty stdout if the user cancels ('c') or stdin hits EOF.
select_vpn_region() {
    local i choice custom_region
    local count="${#PIA_PF_REGIONS[@]}"

    echo "Select a PIA region that supports port forwarding (for Gluetun):" >&2
    for i in "${!PIA_PF_REGIONS[@]}"; do
        printf '  %2d) %s\n' "$((i + 1))" "${PIA_PF_REGIONS[$i]}" >&2
    done
    echo "Enter a number (1-$count), 'custom' for another Gluetun PIA region list, or 'c' to cancel:" >&2

    while true; do
        printf '> ' >&2
        if ! IFS= read -r choice; then
            return 1
        fi

        if [ "$choice" = "c" ] || [ "$choice" = "C" ]; then
            return 1
        fi

        if [ "$choice" = "custom" ]; then
            printf 'Enter Gluetun PIA SERVER_REGIONS value (e.g. Switzerland or AU Sydney,AU Melbourne): ' >&2
            if ! IFS= read -r custom_region; then
                return 1
            fi
            # Trim leading/trailing whitespace.
            custom_region="${custom_region#"${custom_region%%[![:space:]]*}"}"
            custom_region="${custom_region%"${custom_region##*[![:space:]]}"}"
            if [ -n "$custom_region" ]; then
                printf '%s\n' "$custom_region"
                return 0
            fi
            echo "Region cannot be empty." >&2
            continue
        fi

        if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "$count" ]; then
            printf '%s\n' "${PIA_PF_REGIONS[$((choice - 1))]}"
            return 0
        fi

        echo "'$choice' is not a valid option." >&2
    done
}
