#!/bin/bash
# Тест panel-permissions.sh: права доступа non-root панели (UID/GID 10001).
# Требует root (chown/chgrp): запускать в контейнере/VM или через sudo.
set -eu
if [ "$(id -u)" != 0 ]; then
    echo "SKIP: test_panel_permissions.sh требует root (chown/chgrp)"
    exit 0
fi
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
SCRIPT="$ROOT_DIR/packaging/scripts/panel-permissions.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/var/lib/zapret2/managed" "$T/var/lib/smart-dpi-vpn/vpn/awg" \
         "$T/var/lib/smart-dpi-vpn/vless" "$T/etc/smart-dpi-vpn/awg" \
         "$T/opt/zapret2" "$T/var/backups/zapret2" \
         "$T/opt/smart-dpi-vpn/secrets" "$T/opt/smart-dpi-vpn/certs" \
         "$T/run/sdv-agent"
printf 'db' > "$T/var/lib/zapret2/zapret2.sqlite3"
chmod 600 "$T/var/lib/zapret2/zapret2.sqlite3"
printf '{}\n' > "$T/var/lib/zapret2/managed/auth.json"
chmod 600 "$T/var/lib/zapret2/managed/auth.json"
printf '[Interface]\n' > "$T/var/lib/smart-dpi-vpn/vpn/settings.json"
chmod 600 "$T/var/lib/smart-dpi-vpn/vpn/settings.json"
printf '' > "$T/var/lib/smart-dpi-vpn/vpn/vpn.lock"
chmod 644 "$T/var/lib/smart-dpi-vpn/vpn/vpn.lock"
printf 'off\n' > "$T/var/lib/smart-dpi-vpn/vless/active"
chmod 644 "$T/var/lib/smart-dpi-vpn/vless/active"
printf 'x\n' > "$T/etc/smart-dpi-vpn/awg/awg0.conf"
chmod 600 "$T/etc/smart-dpi-vpn/awg/awg0.conf"
printf 'x\n' > "$T/opt/zapret2/config"
chmod 600 "$T/opt/zapret2/config"
printf 'x' > "$T/var/backups/zapret2/data-20260101-000000.sqlite3"
chmod 600 "$T/var/backups/zapret2/data-20260101-000000.sqlite3"
printf 'WEB_PASSWORD=\n' > "$T/opt/smart-dpi-vpn/.env"
chmod 600 "$T/opt/smart-dpi-vpn/.env"
printf 'pw' > "$T/opt/smart-dpi-vpn/secrets/web_password"
chmod 600 "$T/opt/smart-dpi-vpn/secrets/web_password"
chmod 700 "$T/opt/smart-dpi-vpn/secrets"
printf 'key' > "$T/opt/smart-dpi-vpn/certs/server.key"
chmod 600 "$T/opt/smart-dpi-vpn/certs/server.key"
printf 'x' > "$T/run/sdv-agent/agent.sock"
chmod 660 "$T/run/sdv-agent/agent.sock"
chmod 700 "$T/var/lib/smart-dpi-vpn" "$T/var/lib/smart-dpi-vpn/vless"

PANEL_PERMISSIONS_ROOT="$T" bash "$SCRIPT"

fail() { echo "FAIL: $*" >&2; exit 1; }
check_mode() { # path expected-mode
    got=$(stat -c '%a' "$1")
    [ "$got" = "$2" ] || fail "$1: режим $got, ожидался $2"
}
check_reg() { # path expected-gid
    got=$(stat -c '%g' "$1")
    [ "$got" = "$2" ] || fail "$1: группа $got, ожидалась $2"
}

check_mode "$T/var/lib/zapret2" 2775
check_mode "$T/var/lib/zapret2/zapret2.sqlite3" 660
check_mode "$T/var/lib/zapret2/managed/auth.json" 660
check_mode "$T/var/lib/smart-dpi-vpn" 2750
check_mode "$T/var/lib/smart-dpi-vpn/vpn" 2755
check_mode "$T/var/lib/smart-dpi-vpn/vpn/settings.json" 640
check_mode "$T/var/lib/smart-dpi-vpn/vpn/vpn.lock" 660
check_mode "$T/var/lib/smart-dpi-vpn/vless" 2750
check_mode "$T/var/lib/smart-dpi-vpn/vless/active" 644
check_mode "$T/etc/smart-dpi-vpn/awg/awg0.conf" 640
check_mode "$T/opt/zapret2/config" 640
check_mode "$T/var/backups/zapret2/data-20260101-000000.sqlite3" 640
check_mode "$T/opt/smart-dpi-vpn/.env" 660
check_mode "$T/opt/smart-dpi-vpn/secrets" 2770
check_mode "$T/opt/smart-dpi-vpn/secrets/web_password" 640
check_mode "$T/opt/smart-dpi-vpn/certs/server.key" 640
check_mode "$T/run/sdv-agent/agent.sock" 660

for p in "$T/var/lib/zapret2/zapret2.sqlite3" \
         "$T/var/lib/smart-dpi-vpn/vpn/settings.json" \
         "$T/var/lib/smart-dpi-vpn/vpn/vpn.lock" \
         "$T/var/lib/smart-dpi-vpn/vless/active" \
         "$T/etc/smart-dpi-vpn/awg/awg0.conf" \
         "$T/opt/zapret2/config" \
         "$T/var/backups/zapret2/data-20260101-000000.sqlite3" \
         "$T/opt/smart-dpi-vpn/.env" \
         "$T/opt/smart-dpi-vpn/secrets/web_password" \
         "$T/opt/smart-dpi-vpn/certs/server.key" \
         "$T/run/sdv-agent/agent.sock"; do
    check_reg "$p" 10001
done
[ "$(stat -c '%u' "$T/var/lib/zapret2/zapret2.sqlite3")" = "10001" ] \
    || fail "zapret2.sqlite3 должен принадлежать UID 10001"
[ "$(stat -c '%u' "$T/var/lib/smart-dpi-vpn/vpn/settings.json")" = "0" ] \
    || fail "файлы состояния должны остаться за root"

# Идемпотентность: повторный запуск не ломает права.
PANEL_PERMISSIONS_ROOT="$T" bash "$SCRIPT"
check_mode "$T/var/lib/smart-dpi-vpn" 2750
check_mode "$T/var/lib/zapret2/zapret2.sqlite3" 660

# Безопасность: относительные пути и нечисловой UID отклоняются.
if PANEL_PERMISSIONS_ROOT="$T" PANEL_UID=abc bash "$SCRIPT" 2>/dev/null; then
    fail "нечисловой PANEL_UID должен отклоняться"
fi
if [ "$(id -u)" != 0 ] && PANEL_PERMISSIONS_ROOT="" bash "$SCRIPT" 2>/dev/null; then
    fail "без root и без ROOT скрипт должен падать"
fi
echo "PASS test_panel_permissions.sh"
