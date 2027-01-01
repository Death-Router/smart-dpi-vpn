#!/bin/bash
# Тесты preflight-stage2.sh на временном префиксе (PREFLIGHT_ROOT/SRC/SYSTEMCTL).
set -eu
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
SCRIPT="$ROOT_DIR/packaging/scripts/preflight-stage2.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

SRC="$T/src"
mkdir -p "$SRC/app"
printf 'WEB_VERSION = "9.8.4"\n' > "$SRC/app/version.py"

SYSTEMCTL="$T/systemctl"
cat > "$SYSTEMCTL" <<'EOF'
#!/bin/bash
[ "${1:-}" = "is-active" ] || exit 1
unit=""
for arg in "$@"; do
    unit="$arg"
done
case "$unit" in
    smart-dpi-agent|vpn-core.timer|smart-dns|dnsmasq|zapret2|vless-client)
        exit 0 ;;
    *)
        exit 3 ;;
esac
EOF
chmod +x "$SYSTEMCTL"

SYSTEMCTL_FAIL="$T/systemctl-fail"
cat > "$SYSTEMCTL_FAIL" <<'EOF'
#!/bin/bash
exit 3
EOF
chmod +x "$SYSTEMCTL_FAIL"

make_ok_root() {
    R="$T/root-$1"
    rm -rf "$R"
    mkdir -p "$R/etc/smart-dpi-vpn/awg" "$R/var/lib/smart-dpi-vpn/vpn" \
             "$R/var/backups/smart-dpi-vpn" "$R/var/lib/zapret2" \
             "$R/etc/systemd/system" "$R/usr/bin" "$R/usr/local/sbin" \
             "$R/run/smart-dpi-vpn"
    touch "$R/etc/smart-dpi-vpn/split.env" "$R/etc/smart-dpi-vpn/awg/awg0.conf"
    chmod 700 "$R/var/lib/smart-dpi-vpn" "$R/var/backups/smart-dpi-vpn"
    ln -s smart-dpi-vpn "$R/etc/amnezia"
    ln -s smart-dpi-vpn "$R/var/lib/amnezia"
    ln -s smart-dpi-vpn "$R/var/backups/amnezia-split"
    ln -s smart-dpi-vpn "$R/run/amnezia-smart"
    printf '#!/bin/bash\n# new: /etc/smart-dpi-vpn/awg/$CONFIG_FILE.conf\n' > "$R/usr/bin/awg-quick"
    chmod 0755 "$R/usr/bin/awg-quick"
    touch "$R/usr/local/sbin/patch-awg-quick.sh"
    printf 'vless\n' > "$R/var/lib/smart-dpi-vpn/vpn/transport"
    python3 - "$R/var/lib/zapret2/zapret2.sqlite3" <<'PY'
import sqlite3
import sys

conn = sqlite3.connect(sys.argv[1])
conn.executescript("""
    CREATE TABLE schema_meta(version INTEGER, applied_at TEXT, note TEXT);
    INSERT INTO schema_meta VALUES (10, 'now', 'v10');
    CREATE TABLE vpn_core_runtime(key TEXT PRIMARY KEY, value_json TEXT, updated_at TEXT);
    INSERT INTO vpn_core_runtime VALUES ('storage', '"sqlite"', 'now');
""")
conn.commit()
conn.close()
PY
}

run_check() {
    rc=0
    out=$(PREFLIGHT_ROOT="$R" PREFLIGHT_SRC_DIR="$SRC" \
          PREFLIGHT_SYSTEMCTL="$SYSTEMCTL" bash "$SCRIPT" 2>&1) || rc=$?
}

expect_pass() {
    run_check
    if [ "$rc" -ne 0 ]; then
        printf 'expected PASS, got rc=%s:\n%s\n' "$rc" "$out"
        exit 1
    fi
    if ! printf '%s\n' "$out" | grep -q 'FAIL=0'; then
        printf 'missing FAIL=0:\n%s\n' "$out"
        exit 1
    fi
}

expect_fail() {
    local pattern="$1"
    run_check
    if [ "$rc" -eq 0 ]; then
        printf 'expected FAIL (%s), got rc=0:\n%s\n' "$pattern" "$out"
        exit 1
    fi
    if ! printf '%s\n' "$out" | grep -q "$pattern"; then
        printf 'missing failure pattern %s:\n%s\n' "$pattern" "$out"
        exit 1
    fi
    if ! printf '%s\n' "$out" | grep -q 'FAIL=[1-9]'; then
        printf 'missing non-zero FAIL=:\n%s\n' "$out"
        exit 1
    fi
}

# 1) Полностью готовое дерево
make_ok_root ok
expect_pass

# отсутствие legacy /run-симлинка допустимо
rm "$R/run/amnezia-smart"
expect_pass

# 2) Версия ниже 9.8.4
printf 'WEB_VERSION = "9.8.3"\n' > "$SRC/app/version.py"
expect_fail 'FAIL версия проекта 9.8.3'
printf 'WEB_VERSION = "9.8.4"\n' > "$SRC/app/version.py"

# 3) Старый путь не симлинк
make_ok_root oldpath
rm "$R/var/backups/amnezia-split"
mkdir "$R/var/backups/amnezia-split"
expect_fail 'FAIL /var/backups/amnezia-split должен быть симлинком'

# 4) Права каталогов состояния/бэкапов
make_ok_root perms
chmod 755 "$R/var/lib/smart-dpi-vpn"
expect_fail 'FAIL права каталога /var/lib/smart-dpi-vpn'

# 5) awg-quick не пропатчен и нет patch-скрипта
make_ok_root awg
printf '#!/bin/bash\n# old: /etc/amnezia/amneziawg/$CONFIG_FILE.conf\n' > "$R/usr/bin/awg-quick"
rm "$R/usr/local/sbin/patch-awg-quick.sh"
expect_fail 'FAIL /usr/bin/awg-quick не пропатчен'
expect_fail 'FAIL нет /usr/local/sbin/patch-awg-quick.sh'

# 6) SQLite: неверная схема и маркер
make_ok_root db
python3 - "$R/var/lib/zapret2/zapret2.sqlite3" <<'PY'
import sqlite3
import sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("DELETE FROM schema_meta")
conn.execute("INSERT INTO schema_meta VALUES (9, 'old', 'v9')")
conn.execute("UPDATE vpn_core_runtime SET value_json = '\"file\"' WHERE key = 'storage'")
conn.commit()
conn.close()
PY
expect_fail 'FAIL SQLite schema=9'
expect_fail 'FAIL маркер vpn_core_runtime.storage=file'

# 7) Неактивные сервисы и неактивный транспортный юнит
make_ok_root svc
SYSTEMCTL_BAK="$SYSTEMCTL"
SYSTEMCTL="$SYSTEMCTL_FAIL"
expect_fail 'FAIL служба smart-dpi-agent не active'
SYSTEMCTL="$SYSTEMCTL_BAK"
printf 'awg\n' > "$R/var/lib/smart-dpi-vpn/vpn/transport"
expect_fail 'FAIL транспорт awg: amneziawg не active'

# 8) Ссылка на legacy-путь в systemd-юните
make_ok_root units
printf '[Service]\nExecStart=/etc/amnezia/old-script.sh\n' \
    > "$R/etc/systemd/system/legacy.service"
expect_fail 'FAIL в systemd-юнитах есть legacy-пути'
if ! printf '%s\n' "$out" | grep -q 'legacy.service'; then
    printf 'legacy.service не указан в выводе:\n%s\n' "$out"
    exit 1
fi

echo OK
