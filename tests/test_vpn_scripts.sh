#!/bin/bash
set -u

# Automated tests for lib/vpn.sh (Gluetun credential generation, .env updates,
# PIA region selection, and bounded file waits).

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=../lib/vpn.sh
source "$REPO_ROOT/lib/vpn.sh"

PASS_COUNT=0
FAIL_COUNT=0
TMP_ROOT="$(mktemp -d)"
trap 'chmod -R u+rwx "$TMP_ROOT" 2>/dev/null || true; rm -rf "$TMP_ROOT"' EXIT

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

assert_not_exists() {
    local path="$1"
    local msg="$2"
    if [ ! -e "$path" ]; then
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "FAIL: $msg (unexpected path exists: $path)" >&2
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

test_ensure_gluetun_env_creates_matching_scoped_secrets() {
    local dir="$TMP_ROOT/case1/gluetun"
    ensure_gluetun_env "$dir"
    local rc=$?
    assert_eq "0" "$rc" "ensure_gluetun_env returns 0 on fresh dir"
    assert_file_exists "$dir/.env" "gluetun/.env created"
    assert_file_exists "$dir/deluge.env" "gluetun/deluge.env created"
    assert_file_exists "$dir/auth/config.toml" "gluetun/auth/config.toml created"
    assert_mode "600" "$dir/.env" "gluetun/.env has mode 600"
    assert_mode "600" "$dir/deluge.env" "gluetun/deluge.env has mode 600"
    assert_mode "700" "$dir/auth" "gluetun/auth dir has mode 700"
    assert_mode "600" "$dir/auth/config.toml" "gluetun/auth/config.toml has mode 600"

    if [ -f "$dir/.env" ] && [ -f "$dir/deluge.env" ] && [ -f "$dir/auth/config.toml" ]; then
        local default_role ctrl_user ctrl_pass proxy_user proxy_pass
        default_role="$(grep '^HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE=' "$dir/.env" || true)"
        proxy_user="$(grep '^HTTPPROXY_USER=' "$dir/.env" | cut -d= -f2-)"
        proxy_pass="$(grep '^HTTPPROXY_PASSWORD=' "$dir/.env" | cut -d= -f2-)"
        ctrl_user="$(grep '^GLUETUN_CONTROL_SERVER_USERNAME=' "$dir/deluge.env" | cut -d= -f2-)"
        ctrl_pass="$(grep '^GLUETUN_CONTROL_SERVER_PASSWORD=' "$dir/deluge.env" | cut -d= -f2-)"

        assert_eq "" "$default_role" "gluetun/.env does not grant full-access default role"
        assert_eq "gluetun" "$ctrl_user" "control server username is gluetun"
        assert_eq "mediabox" "$proxy_user" "HTTP proxy username is mediabox"
        assert_eq "64" "${#ctrl_pass}" "control server password is 64 hex chars"
        assert_eq "64" "${#proxy_pass}" "HTTP proxy password is 64 hex chars"
        assert_ne "$ctrl_pass" "$proxy_pass" "control server and proxy passwords are distinct"

        local parsed_toml
        parsed_toml="$(python3 -c '
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    data = tomllib.load(f)
roles = data.get("roles", [])
assert len(roles) == 1
r = roles[0]
routes = r.get("routes", [])
assert all(rt.startswith("GET ") for rt in routes), routes
assert "GET /v1/portforward" in routes
assert "GET /v1/openvpn/portforwarded" in routes
print(r.get("auth"), r.get("username"), r.get("password"))
' "$dir/auth/config.toml" 2>/dev/null || true)"
        assert_eq "basic gluetun $ctrl_pass" "$parsed_toml" "auth/config.toml scopes basic auth to read-only GET routes and matches deluge.env"
    fi
}

test_ensure_gluetun_env_preserves_existing_and_fixes_permissions() {
    local dir="$TMP_ROOT/case2/gluetun"
    ensure_gluetun_env "$dir"
    if [ ! -f "$dir/.env" ] || [ ! -f "$dir/deluge.env" ] || [ ! -f "$dir/auth/config.toml" ]; then
        echo "FAIL: prerequisite files missing in preserve test" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
        return
    fi
    local before_env before_deluge before_toml
    before_env="$(cat "$dir/.env")"
    before_deluge="$(cat "$dir/deluge.env")"
    before_toml="$(cat "$dir/auth/config.toml")"
    chmod 644 "$dir/.env" "$dir/deluge.env" "$dir/auth/config.toml"
    chmod 755 "$dir/auth"

    ensure_gluetun_env "$dir"
    local rc=$?
    assert_eq "0" "$rc" "ensure_gluetun_env succeeds when all three files exist"
    assert_eq "$before_env" "$(cat "$dir/.env")" "existing gluetun/.env is not overwritten"
    assert_eq "$before_deluge" "$(cat "$dir/deluge.env")" "existing gluetun/deluge.env is not overwritten"
    assert_eq "$before_toml" "$(cat "$dir/auth/config.toml")" "existing gluetun/auth/config.toml is not overwritten"
    assert_mode "600" "$dir/.env" "gluetun/.env permissions restored to 600"
    assert_mode "600" "$dir/deluge.env" "gluetun/deluge.env permissions restored to 600"
    assert_mode "700" "$dir/auth" "gluetun/auth dir permissions restored to 700"
    assert_mode "600" "$dir/auth/config.toml" "gluetun/auth/config.toml permissions restored to 600"
}

test_ensure_gluetun_env_fails_on_all_partial_states() {
    local dir rc

    # Only .env exists
    dir="$TMP_ROOT/case3a/gluetun"
    mkdir -p "$dir"
    printf 'HTTPPROXY_USER=mediabox\n' > "$dir/.env"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails if only .env exists"

    # Reverse: only deluge.env exists
    dir="$TMP_ROOT/case3b/gluetun"
    mkdir -p "$dir"
    printf 'GLUETUN_CONTROL_SERVER_USERNAME=gluetun\n' > "$dir/deluge.env"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails if only deluge.env exists"

    # Only auth/config.toml exists
    dir="$TMP_ROOT/case3c/gluetun"
    mkdir -p "$dir/auth"
    printf '[[roles]]\n' > "$dir/auth/config.toml"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails if only auth/config.toml exists"

    # .env and deluge.env exist, auth/config.toml missing
    dir="$TMP_ROOT/case3d/gluetun"
    mkdir -p "$dir"
    printf 'HTTPPROXY_USER=mediabox\n' > "$dir/.env"
    printf 'GLUETUN_CONTROL_SERVER_USERNAME=gluetun\n' > "$dir/deluge.env"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails if auth/config.toml is missing"
}

test_ensure_gluetun_env_cleans_up_on_write_failure() {
    local dir rc

    # Directory blocking gluetun/.env
    dir="$TMP_ROOT/case4a/gluetun"
    mkdir -p "$dir/.env"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails when .env is a directory"
    assert_not_exists "$dir/deluge.env" "no partial deluge.env left behind when .env fails"
    assert_not_exists "$dir/auth/config.toml" "no partial auth/config.toml left behind when .env fails"

    # Directory blocking gluetun/auth/config.toml (fails on later write)
    dir="$TMP_ROOT/case4b/gluetun"
    mkdir -p "$dir/auth/config.toml"
    rc=0
    ensure_gluetun_env "$dir" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "ensure_gluetun_env fails when auth/config.toml is a directory"
    assert_not_exists "$dir/.env" "partial .env cleaned up when auth/config.toml write fails"
    assert_not_exists "$dir/deluge.env" "partial deluge.env cleaned up when auth/config.toml write fails"
}

test_set_and_remove_env_var() {
    local env_file="$TMP_ROOT/case5.env"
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

    # Special characters in values being set (&, \, /, |)
    set_env_var "$env_file" "SPECIAL_VAL" 'a&b\c/d|e'
    assert_eq 'SPECIAL_VAL=a&b\c/d|e' "$(grep '^SPECIAL_VAL=' "$env_file" || true)" "set_env_var appends value with &, \\, /, | literally"
    set_env_var "$env_file" "SPECIAL_VAL" 'x\y&z|w/v'
    assert_eq 'SPECIAL_VAL=x\y&z|w/v' "$(grep '^SPECIAL_VAL=' "$env_file" || true)" "set_env_var replaces value with &, \\, /, | literally"

    remove_env_var "$env_file" "VPN_REMOTE"
    assert_eq "0" "$(grep -c '^VPN_REMOTE=' "$env_file" || true)" "remove_env_var removes legacy VPN_REMOTE"
    assert_eq "PIAUNAME=p1234567" "$(grep '^PIAUNAME=' "$env_file" || true)" "remove_env_var preserves other variables"
    assert_eq "VPN_REGION=Switzerland,Netherlands" "$(grep '^VPN_REGION=' "$env_file" || true)" "remove_env_var preserves VPN_REGION"

    # Read-only directory must fail without modifying original file
    local ro_dir="$TMP_ROOT/case5_ro"
    mkdir -p "$ro_dir"
    printf 'VPN_REGION=AU Sydney\n' > "$ro_dir/.env"
    chmod 500 "$ro_dir"
    local rc=0
    set_env_var "$ro_dir/.env" "VPN_REGION" "Switzerland" 2>/dev/null || rc=$?
    assert_ne "0" "$rc" "set_env_var fails when temp file cannot be created"
    assert_eq "VPN_REGION=AU Sydney" "$(cat "$ro_dir/.env")" "original .env preserved on set_env_var failure"
    chmod 700 "$ro_dir"
}

test_select_vpn_region_menu_octal_custom_and_cancel() {
    local selected rc

    selected="$(printf '1\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "select_vpn_region returns 0 on valid numbered choice"
    assert_eq "AU Adelaide" "$selected" "choice 1 selects AU Adelaide"

    # Leading-zero choices must be parsed as decimal, not octal (c2)
    selected="$(printf '08\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "choice 08 succeeds without octal base error"
    assert_eq "JP Tokyo" "$selected" "choice 08 selects JP Tokyo"

    selected="$(printf '09\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "choice 09 succeeds without octal base error"
    assert_eq "CA Toronto" "$selected" "choice 09 selects CA Toronto"

    selected="$(printf '010\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "choice 010 succeeds as decimal 10"
    assert_eq "CA Montreal" "$selected" "choice 010 selects CA Montreal (not octal 8)"

    # Custom valid region
    selected="$(printf 'custom\nSwitzerland,Netherlands\n' | select_vpn_region 2>/dev/null)"
    rc=$?
    assert_eq "0" "$rc" "select_vpn_region returns 0 on custom region"
    assert_eq "Switzerland,Netherlands" "$selected" "custom choice returns entered region list"

    # Unsafe dotenv characters (#, $, ', ") rejected in custom input (f7)
    local bad_input
    # shellcheck disable=SC2016
    for bad_input in 'AU Sydney #comment' 'AU $HOME' "'AU Sydney'" '"AU Sydney"'; do
        rc=0
        selected="$(printf 'custom\n%s\nc\n' "$bad_input" | select_vpn_region 2>/dev/null)" || rc=$?
        assert_ne "0" "$rc" "custom input '$bad_input' is rejected"
        assert_eq "" "$selected" "rejected custom input '$bad_input' outputs nothing"
    done

    # Cancel returns non-zero with empty output
    rc=0
    selected="$(printf 'c\n' | select_vpn_region 2>/dev/null)" || rc=$?
    assert_ne "0" "$rc" "select_vpn_region returns non-zero when cancelled"
    assert_eq "" "$selected" "cancelled selection outputs empty string"
}

test_pia_pf_regions_match_gluetun_names() {
    local joined
    joined="$(printf '%s\n' "${PIA_PF_REGIONS[@]}")"
    assert_eq "1" "$(printf '%s\n' "$joined" | grep -cx 'JP Tokyo' || true)" "PIA_PF_REGIONS includes JP Tokyo"
    assert_eq "1" "$(printf '%s\n' "$joined" | grep -cx 'DE Berlin' || true)" "PIA_PF_REGIONS includes DE Berlin"
    assert_eq "1" "$(printf '%s\n' "$joined" | grep -cx 'DE Frankfurt' || true)" "PIA_PF_REGIONS includes DE Frankfurt"
    assert_eq "1" "$(printf '%s\n' "$joined" | grep -cx 'SE Stockholm' || true)" "PIA_PF_REGIONS includes SE Stockholm"
    assert_eq "0" "$(printf '%s\n' "$joined" | grep -cx 'Japan' || true)" "PIA_PF_REGIONS does not include invalid name Japan"
    assert_eq "0" "$(printf '%s\n' "$joined" | grep -cx 'Germany' || true)" "PIA_PF_REGIONS does not include invalid name Germany"
    assert_eq "0" "$(printf '%s\n' "$joined" | grep -cx 'Sweden' || true)" "PIA_PF_REGIONS does not include invalid name Sweden"
}

test_wait_for_file() {
    if ! declare -F wait_for_file > /dev/null 2>&1; then
        echo "FAIL: wait_for_file function is not defined in lib/vpn.sh" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
        return
    fi

    local existing="$TMP_ROOT/present.conf"
    : > "$existing"
    local rc=0
    wait_for_file "$existing" 2 || rc=$?
    assert_eq "0" "$rc" "wait_for_file returns 0 when file exists"

    rc=0
    wait_for_file "$TMP_ROOT/never-created.conf" 1 || rc=$?
    assert_ne "0" "$rc" "wait_for_file returns non-zero after timeout"
}

test_ensure_gluetun_env_creates_matching_scoped_secrets
test_ensure_gluetun_env_preserves_existing_and_fixes_permissions
test_ensure_gluetun_env_fails_on_all_partial_states
test_ensure_gluetun_env_cleans_up_on_write_failure
test_set_and_remove_env_var
test_select_vpn_region_menu_octal_custom_and_cancel
test_pia_pf_regions_match_gluetun_names
test_wait_for_file

echo "Tests finished: $PASS_COUNT passed, $FAIL_COUNT failed"
[ "$FAIL_COUNT" -eq 0 ]
