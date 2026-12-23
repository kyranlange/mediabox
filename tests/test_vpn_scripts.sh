#!/bin/bash
set -u

# Automated tests for lib/vpn.sh (Gluetun credential generation, .env updates,
# and PIA region selection).

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=../lib/vpn.sh
source "$REPO_ROOT/lib/vpn.sh"

PASS_COUNT=0
FAIL_COUNT=0
TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

assert_eq() {
    local expected="$1"
    local actual="$2"
    local msg="$3"
    if [ "$expected" = "$actual" ]; then
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "FAIL: $msg (expected: '$expected', actual: '$actual')" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

assert_ne() {
    local unexpected="$1"
    local actual="$2"
    local msg="$3"
    if [ "$unexpected" != "$actual" ]; then
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "FAIL: $msg (unexpected value: '$actual')" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

assert_file_exists() {
    local path="$1"
    local msg="$2"
    if [ -f "$path" ]; then
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "FAIL: $msg (missing file: $path)" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

assert_mode() {
    local expected="$1"
    local path="$2"
    local msg="$3"
    if [ ! -e "$path" ]; then
        echo "FAIL: $msg (missing file: $path)" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
        return
    fi
    local actual
    actual="$(stat -c '%a' "$path")"
    assert_eq "$expected" "$actual" "$msg"
}

test_ensure_gluetun_env_creates_matching_secrets() {
    local dir="$TMP_ROOT/case1/gluetun"
    ensure_gluetun_env "$dir"
    local rc=$?
    assert_eq "0" "$rc" "ensure_gluetun_env returns 0 on fresh dir"
    assert_file_exists "$dir/.env" "gluetun/.env created"
    assert_file_exists "$dir/deluge.env" "gluetun/deluge.env created"
    assert_mode "600" "$dir/.env" "gluetun/.env has mode 600"
    assert_mode "600" "$dir/deluge.env" "gluetun/deluge.env has mode 600"

    if [ -f "$dir/.env" ] && [ -f "$dir/deluge.env" ]; then
        local role_json ctrl_user ctrl_pass proxy_user proxy_pass
        role_json="$(grep '^HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE=' "$dir/.env" | cut -d= -f2-)"
        proxy_user="$(grep '^HTTPPROXY_USER=' "$dir/.env" | cut -d= -f2-)"
        proxy_pass="$(grep '^HTTPPROXY_PASSWORD=' "$dir/.env" | cut -d= -f2-)"
        ctrl_user="$(grep '^GLUETUN_CONTROL_SERVER_USERNAME=' "$dir/deluge.env" | cut -d= -f2-)"
        ctrl_pass="$(grep '^GLUETUN_CONTROL_SERVER_PASSWORD=' "$dir/deluge.env" | cut -d= -f2-)"

        assert_eq "gluetun" "$ctrl_user" "control server username is gluetun"
        assert_eq "mediabox" "$proxy_user" "HTTP proxy username is mediabox"
        assert_eq "64" "${#ctrl_pass}" "control server password is 64 hex chars"
        assert_eq "64" "${#proxy_pass}" "HTTP proxy password is 64 hex chars"
        assert_ne "$ctrl_pass" "$proxy_pass" "control server and proxy passwords are distinct"

        local parsed_json
        parsed_json="$(python3 -c '
import json, sys
d = json.loads(sys.argv[1])
print(d.get("auth"), d.get("username"), d.get("password"))
' "$role_json" 2>/dev/null || true)"
        assert_eq "basic gluetun $ctrl_pass" "$parsed_json" "HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE is valid JSON matching deluge.env"
    fi
}

test_ensure_gluetun_env_preserves_existing_and_fixes_permissions() {
    local dir="$TMP_ROOT/case2/gluetun"
    ensure_gluetun_env "$dir"
    if [ ! -f "$dir/.env" ] || [ ! -f "$dir/deluge.env" ]; then
        echo "FAIL: prerequisite files missing in preserve test" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
        return
    fi
    local before_env before_deluge
    before_env="$(cat "$dir/.env")"
    before_deluge="$(cat "$dir/deluge.env")"
    chmod 644 "$dir/.env" "$dir/deluge.env"

    ensure_gluetun_env "$dir"
    local rc=$?
    assert_eq "0" "$rc" "ensure_gluetun_env succeeds when files already exist"
    assert_eq "$before_env" "$(cat "$dir/.env")" "existing gluetun/.env is not overwritten"
    assert_eq "$before_deluge" "$(cat "$dir/deluge.env")" "existing gluetun/deluge.env is not overwritten"
    assert_mode "600" "$dir/.env" "gluetun/.env permissions restored to 600"
    assert_mode "600" "$dir/deluge.env" "gluetun/deluge.env permissions restored to 600"
}

test_ensure_gluetun_env_fails_on_partial_state() {
    local dir="$TMP_ROOT/case3/gluetun"
    mkdir -p "$dir"
    printf 'HTTPPROXY_USER=mediabox\n' > "$dir/.env"
    local rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails if deluge.env is missing while .env exists"
}

test_set_and_remove_env_var() {
    local env_file="$TMP_ROOT/case4.env"
    cat <<'EOF' > "$env_file"
PIAUNAME=p1234567
PIAPASS=a=b/c&d
VPN_REMOTE=sydney.privacy.network
EOF

    set_env_var "$env_file" "VPN_REGION" "AU Sydney"
    assert_eq "VPN_REGION=AU Sydney" "$(grep '^VPN_REGION=' "$env_file" || true)" "set_env_var appends missing key"
    assert_eq "PIAPASS=a=b/c&d" "$(grep '^PIAPASS=' "$env_file" || true)" "set_env_var preserves special characters in other values"

    set_env_var "$env_file" "VPN_REGION" "Switzerland,Netherlands"
    assert_eq "VPN_REGION=Switzerland,Netherlands" "$(grep '^VPN_REGION=' "$env_file" || true)" "set_env_var updates existing key in place"
    assert_eq "1" "$(grep -c '^VPN_REGION=' "$env_file" || true)" "set_env_var does not duplicate key"

    remove_env_var "$env_file" "VPN_REMOTE"
    assert_eq "0" "$(grep -c '^VPN_REMOTE=' "$env_file" || true)" "remove_env_var removes legacy VPN_REMOTE"
    assert_eq "PIAUNAME=p1234567" "$(grep '^PIAUNAME=' "$env_file" || true)" "remove_env_var preserves other variables"
    assert_eq "VPN_REGION=Switzerland,Netherlands" "$(grep '^VPN_REGION=' "$env_file" || true)" "remove_env_var preserves VPN_REGION"
}

test_select_vpn_region_menu_custom_and_cancel() {
    local selected rc

    selected="$(printf '1\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "select_vpn_region returns 0 on valid numbered choice"
    assert_eq "AU Adelaide" "$selected" "choice 1 selects AU Adelaide"

    selected="$(printf 'custom\nSwitzerland,Netherlands\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "select_vpn_region returns 0 on custom region"
    assert_eq "Switzerland,Netherlands" "$selected" "custom choice returns entered region list"

    rc=0
    selected="$(printf 'c\n' | select_vpn_region 2>/dev/null)" || rc=$?
    assert_ne "0" "$rc" "select_vpn_region returns non-zero when cancelled"
    assert_eq "" "$selected" "cancelled selection outputs empty string"
}

test_ensure_gluetun_env_creates_matching_secrets
test_ensure_gluetun_env_preserves_existing_and_fixes_permissions
test_ensure_gluetun_env_fails_on_partial_state
test_set_and_remove_env_var
test_select_vpn_region_menu_custom_and_cancel

echo "Tests finished: $PASS_COUNT passed, $FAIL_COUNT failed"
[ "$FAIL_COUNT" -eq 0 ]
