#!/bin/bash
# Интеграционный тест retire-legacy-paths.sh на временном корне (RETIRE_ROOT).
set -eu
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
RETIRE="$ROOT_DIR/packaging/scripts/retire-legacy-paths.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

make_tree() {
    local H="$1"
    mkdir -p "$H/etc/smart-dpi-vpn/awg" "$H/var/lib/smart-dpi-vpn/vpn" \
             "$H/var/backups/smart-dpi-vpn" "$H/run/smart-dpi-vpn" \
             "$H/usr/local/sbin"
    printf 'WAN_IF=wan0\n' > "$H/etc/smart-dpi-vpn/split.env"
    printf '[Interface]\n' > "$H/etc/smart-dpi-vpn/awg/awg0.conf"
    printf 'legacy state\n' > "$H/var/lib/smart-dpi-vpn/vpn/state.json"
    printf '# manual\n' > "$H/etc/smart-dpi-vpn/hopeless.txt"
    : > "$H/var/lib/smart-dpi-vpn/vpn/state.json.lock"
    printf '#!/bin/bash\n' > "$H/usr/local/sbin/migrate-legacy-paths.sh"
    chmod 755 "$H/usr/local/sbin/migrate-legacy-paths.sh"
    ln -s smart-dpi-vpn "$H/etc/amnezia"
    ln -s smart-dpi-vpn "$H/var/lib/amnezia"
    ln -s smart-dpi-vpn "$H/var/backups/amnezia-split"
    ln -s smart-dpi-vpn "$H/run/amnezia-smart"
    ln -s awg "$H/etc/smart-dpi-vpn/amneziawg"
    # legacy-хвосты Premium/vpn-smart с прежних установок
    mkdir -p "$H/etc/systemd/system/multi-user.target.wants" \
             "$H/etc/systemd/system/premium-ping.timer.d"
    printf '[Unit]\n' > "$H/etc/systemd/system/premium-ping.timer"
    printf '[Unit]\n' > "$H/etc/systemd/system/premium-ping.service"
    printf '[Unit]\n' > "$H/etc/systemd/system/premium-collect.service"
    printf '[Unit]\n' > "$H/etc/systemd/system/vpn-smart.timer"
    ln -s /etc/systemd/system/premium-ping.timer \
        "$H/etc/systemd/system/multi-user.target.wants/premium-ping.timer"
    printf '#!/bin/bash\n' > "$H/usr/local/sbin/premium-ping.sh"
    printf '#!/bin/bash\n' > "$H/usr/local/sbin/premium-refresh.sh"
    printf '#!/bin/bash\n' > "$H/usr/local/sbin/vpn-smart.sh"
    mkdir -p "$H/var/lib/zapret2"
    python3 - "$H/var/lib/zapret2/zapret2.sqlite3" <<'PY'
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

# 1) полное дерево этапа 1
H1="$T/host1"
make_tree "$H1"
RETIRE_ROOT="$H1" RETIRE_QUIET=1 bash "$RETIRE"

for p in etc/amnezia var/lib/amnezia var/backups/amnezia-split run/amnezia-smart \
         etc/smart-dpi-vpn/amneziawg; do
    [ ! -e "$H1/$p" ] && [ ! -L "$H1/$p" ] || {
        printf 'симлинк не удалён: %s\n' "$p" >&2; exit 1; }
done
[ -e "$H1/var/lib/smart-dpi-vpn/vpn/vpn.lock" ]
[ ! -e "$H1/var/lib/smart-dpi-vpn/vpn/state.json.lock" ]
[ ! -e "$H1/usr/local/sbin/migrate-legacy-paths.sh" ]
[ -f "$H1/etc/smart-dpi-vpn/split.env" ]
[ -f "$H1/etc/smart-dpi-vpn/awg/awg0.conf" ]
for p in etc/systemd/system/premium-ping.timer etc/systemd/system/premium-ping.service \
         etc/systemd/system/premium-collect.service etc/systemd/system/vpn-smart.timer \
         etc/systemd/system/premium-ping.timer.d \
         etc/systemd/system/multi-user.target.wants/premium-ping.timer \
         usr/local/sbin/premium-ping.sh usr/local/sbin/premium-refresh.sh \
         usr/local/sbin/vpn-smart.sh; do
    [ ! -e "$H1/$p" ] && [ ! -L "$H1/$p" ] || {
        printf 'legacy-хвост не удалён: %s\n' "$p" >&2; exit 1; }
done
backup=$(find "$H1/var/backups/smart-dpi-vpn" -maxdepth 1 -type d -name 'legacy-stage2-*')
[ -n "$backup" ]
[ -f "$backup/state.json" ]
[ -f "$backup/hopeless.txt" ]
[ ! -e "$H1/var/lib/smart-dpi-vpn/vpn/state.json" ]
[ ! -e "$H1/etc/smart-dpi-vpn/hopeless.txt" ]
[ "$(stat -c %a "$backup")" = "700" ]

# 2) повторный запуск идемпотентен
RETIRE_ROOT="$H1" RETIRE_QUIET=1 bash "$RETIRE"
[ "$(find "$H1/var/backups/smart-dpi-vpn" -maxdepth 1 -type d -name 'legacy-stage2-*' | wc -l)" = "1" ]

# 3) чужие цели и настоящие каталоги не трогаем
H2="$T/host2"
mkdir -p "$H2/etc/other" "$H2/var/lib/amnezia" "$H2/etc/smart-dpi-vpn/other" \
         "$H2/var/lib/smart-dpi-vpn/vpn"
printf 'keep\n' > "$H2/var/lib/amnezia/keep.txt"
ln -s other "$H2/etc/amnezia"
ln -s other "$H2/etc/smart-dpi-vpn/amneziawg"
RETIRE_ROOT="$H2" RETIRE_QUIET=1 bash "$RETIRE"
[ -L "$H2/etc/amnezia" ]
[ -L "$H2/etc/smart-dpi-vpn/amneziawg" ]
[ -f "$H2/var/lib/amnezia/keep.txt" ]
[ -e "$H2/var/lib/smart-dpi-vpn/vpn/vpn.lock" ]

# 3b) без SQLite v10 legacy-файлы не трогаем
H2B="$T/host2b"
mkdir -p "$H2B/etc/smart-dpi-vpn" "$H2B/var/lib/smart-dpi-vpn/vpn"
printf 'old\n' > "$H2B/var/lib/smart-dpi-vpn/vpn/state.json"
printf 'old\n' > "$H2B/etc/smart-dpi-vpn/hopeless.txt"
RETIRE_ROOT="$H2B" RETIRE_QUIET=1 bash "$RETIRE"
[ -f "$H2B/var/lib/smart-dpi-vpn/vpn/state.json" ]
[ -f "$H2B/etc/smart-dpi-vpn/hopeless.txt" ]
[ -z "$(find "$H2B/var/backups/smart-dpi-vpn" -maxdepth 1 -name 'legacy-stage2-*' 2>/dev/null)" ]

# 4) пустое дерево
H3="$T/host3"
mkdir -p "$H3/var/lib/smart-dpi-vpn/vpn"
RETIRE_ROOT="$H3" RETIRE_QUIET=1 bash "$RETIRE"
[ -e "$H3/var/lib/smart-dpi-vpn/vpn/vpn.lock" ]
[ -z "$(find "$H3" -maxdepth 2 -name 'legacy-stage2-*')" ]

# 5) настоящие каталоги, пересозданные legacy-таймером, уходят в бэкап
H4="$T/host4"
make_tree "$H4"
rm -f "$H4/etc/amnezia" "$H4/var/lib/amnezia" "$H4/var/backups/amnezia-split"
mkdir -p "$H4/var/lib/amnezia/premium" "$H4/etc/amnezia/amneziawg" \
         "$H4/var/backups/amnezia-split/old"
printf 'alive\n' > "$H4/var/lib/amnezia/premium/ping-status"
: > "$H4/var/lib/amnezia/premium/ping.lock"
printf 'old\n' > "$H4/etc/amnezia/amneziawg/awg0.conf"
printf 'old\n' > "$H4/var/backups/amnezia-split/old/file"
RETIRE_ROOT="$H4" RETIRE_QUIET=1 bash "$RETIRE"
for p in var/lib/amnezia etc/amnezia var/backups/amnezia-split; do
    [ ! -e "$H4/$p" ] || { printf 'legacy-каталог не перенесён: %s\n' "$p" >&2; exit 1; }
done
backup4=$(find "$H4/var/backups/smart-dpi-vpn" -maxdepth 1 -type d -name 'legacy-stage2-*')
[ -n "$backup4" ]
[ -f "$backup4/var/lib/amnezia/premium/ping-status" ]
[ -f "$backup4/etc/amnezia/amneziawg/awg0.conf" ]
[ -f "$backup4/var/backups/amnezia-split/old/file" ]

echo OK
