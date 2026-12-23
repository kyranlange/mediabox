#!/bin/bash

# Shared Gluetun VPN helper functions sourced by mediabox.sh and change_vpn.sh.
# Requires bash and openssl (for ensure_gluetun_env).

# Curated Gluetun PIA SERVER_REGIONS verified with port_forward=true via
# `qmcgaw/gluetun format-servers -private-internet-access -format json`.
PIA_PF_REGIONS=(
    "AU Adelaide"
    "AU Sydney"
    "AU Melbourne"
    "AU Perth"
    "AU Brisbane"
    "New Zealand"
    "Singapore"
    "JP Tokyo"
    "CA Toronto"
    "CA Montreal"
    "CA Vancouver"
    "Switzerland"
    "Netherlands"
    "DE Berlin"
    "DE Frankfurt"
    "SE Stockholm"
    "UK London"
    "UK Manchester"
)

# ensure_gluetun_env <gluetun_dir>
# Generates matching credentials for Gluetun's authenticated HTTP proxy
# (<gluetun_dir>/.env) and Deluge's read-only loopback control-server role
# (<gluetun_dir>/auth/config.toml + <gluetun_dir>/deluge.env) with mode 600
# (700 on <gluetun_dir>/auth). Preserves complete existing sets without rotating
# credentials; fails on partial or non-regular targets and cleans up on error.
# Dependencies: openssl. Side-effects: creates <gluetun_dir>/auth and 3 files.
ensure_gluetun_env() {
    local gluetun_dir="${1:-gluetun}"
    local env_file="$gluetun_dir/.env"
    local deluge_env_file="$gluetun_dir/deluge.env"
    local auth_dir="$gluetun_dir/auth"
    local auth_config_file="$auth_dir/config.toml"
    local target

    for target in "$env_file" "$deluge_env_file" "$auth_config_file"; do
        if { [ -e "$target" ] || [ -L "$target" ]; } && [ ! -f "$target" ]; then
            echo "Error: $target exists and is not a regular file." >&2
            return 1
        fi
    done

    if [ -f "$env_file" ] && [ -f "$deluge_env_file" ] && [ -f "$auth_config_file" ]; then
        if ! chmod 700 "$auth_dir" || ! chmod 600 "$env_file" "$deluge_env_file" "$auth_config_file"; then
            echo "Unable to secure Gluetun credential files in $gluetun_dir." >&2
            return 1
        fi
        return 0
    fi

    if [ -f "$env_file" ] || [ -f "$deluge_env_file" ] || [ -f "$auth_config_file" ]; then
        echo "Error: partial Gluetun credential state in $gluetun_dir." >&2
        echo "Expected all or none of: $env_file, $deluge_env_file, $auth_config_file." >&2
        echo "Restore missing files or remove the remaining ones so credentials stay in sync." >&2
        return 1
    fi

    if ! command -v openssl > /dev/null 2>&1; then
        echo "OpenSSL is required to generate Gluetun credentials." >&2
        return 1
    fi

    mkdir -p "$auth_dir" && chmod 700 "$auth_dir" || return 1

    local ctrl_pass proxy_pass
    ctrl_pass="$(openssl rand -hex 32)" || return 1
    proxy_pass="$(openssl rand -hex 32)" || return 1

    # Write under umask 077 and chain writes so any failure cleans up partials.
    if ! (
        umask 077
        printf 'HTTPPROXY_USER=mediabox\nHTTPPROXY_PASSWORD=%s\n' "$proxy_pass" > "$env_file" &&
        printf 'GLUETUN_CONTROL_SERVER_USERNAME=gluetun\nGLUETUN_CONTROL_SERVER_PASSWORD=%s\n' "$ctrl_pass" > "$deluge_env_file" &&
        cat <<EOF > "$auth_config_file"
[[roles]]
name = "deluge-portforward"
routes = [
    "GET /v1/portforward",
    "GET /v1/openvpn/portforwarded",
    "GET /v1/publicip/ip",
    "GET /v1/vpn/status"
]
auth = "basic"
username = "gluetun"
password = "$ctrl_pass"
EOF
    ); then
        rm -f "$env_file" "$deluge_env_file" "$auth_config_file"
        echo "Unable to write Gluetun credentials in $gluetun_dir." >&2
        return 1
    fi

    if ! chmod 600 "$env_file" "$deluge_env_file" "$auth_config_file"; then
        rm -f "$env_file" "$deluge_env_file" "$auth_config_file"
        echo "Unable to secure Gluetun credential files in $gluetun_dir." >&2
        return 1
    fi
}

# set_env_var <env_file> <key> <value>
# Replaces an existing KEY=... line or appends KEY=VALUE atomically without
# interpreting regex or delimiter characters in <value>. Cleans up the temp file
# and leaves <env_file> untouched on any write error.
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
                    printf '%s=%s\n' "$key" "$value" >> "$tmp_file" || { rm -f "$tmp_file"; return 1; }
                    found=1
                fi
            else
                printf '%s\n' "$line" >> "$tmp_file" || { rm -f "$tmp_file"; return 1; }
            fi
        done < "$env_file"
    fi

    if [ "$found" -eq 0 ]; then
        printf '%s=%s\n' "$key" "$value" >> "$tmp_file" || { rm -f "$tmp_file"; return 1; }
    fi

    if [ -f "$env_file" ]; then
        chmod --reference="$env_file" "$tmp_file" 2>/dev/null || true
    fi
    mv "$tmp_file" "$env_file" || { rm -f "$tmp_file"; return 1; }
}

# remove_env_var <env_file> <key>
# Removes all lines starting with KEY= from <env_file> atomically. Cleans up the
# temp file and leaves <env_file> untouched on any write error.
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
            printf '%s\n' "$line" >> "$tmp_file" || { rm -f "$tmp_file"; return 1; }
        fi
    done < "$env_file"

    chmod --reference="$env_file" "$tmp_file" 2>/dev/null || true
    mv "$tmp_file" "$env_file" || { rm -f "$tmp_file"; return 1; }
}

# select_vpn_region
# Prompts on stderr for a PIA port-forwarding region from PIA_PF_REGIONS or a
# custom Gluetun SERVER_REGIONS value, and prints the selection to stdout.
# Rejects characters (#, $, quotes, backticks) that alter Compose dotenv parsing.
# Returns 1 with empty stdout if the user cancels ('c') or stdin hits EOF.
select_vpn_region() {
    local i choice num custom_region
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
            if [ -z "$custom_region" ]; then
                echo "Region cannot be empty." >&2
                continue
            fi
            if [[ "$custom_region" == *[\#\$'"'\''`']* ]]; then
                echo "Region cannot contain #, \$, quotes, or backticks." >&2
                continue
            fi
            printf '%s\n' "$custom_region"
            return 0
        fi

        if [[ "$choice" =~ ^[0-9]+$ ]]; then
            # Force base 10 so leading zeros (08, 09, 010) are not parsed as octal.
            num=$((10#$choice))
            if [ "$num" -ge 1 ] && [ "$num" -le "$count" ]; then
                printf '%s\n' "${PIA_PF_REGIONS[$((num - 1))]}"
                return 0
            fi
        fi

        echo "'$choice' is not a valid option." >&2
    done
}

# wait_for_file <path> [timeout_seconds]
# Polls once per second until <path> exists as a regular file or <timeout_seconds>
# elapses (default 120s). Returns 0 when found, 1 on timeout.
wait_for_file() {
    local path="$1"
    local timeout="${2:-120}"
    local elapsed=0

    while [ ! -f "$path" ]; do
        if [ "$elapsed" -ge "$timeout" ]; then
            return 1
        fi
        sleep 1
        elapsed=$((elapsed + 1))
    done
    return 0
}
