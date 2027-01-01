#!/bin/bash
# Интеграционный тест migrate-legacy-paths.sh на временном корне (MIGRATE_ROOT).
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
MIGRATE="$ROOT/packaging/scripts/migrate-legacy-paths.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

run_migrate() {
    MIGRATE_ROOT="$1" MIGRATE_QUIET=1 bash "$MIGRATE"
}

# 1) миграция старого дерева
H1="$T/host1"
mkdir -p "$H1/etc/amnezia/amneziawg" "$H1/var/lib/amnezia/vpn" \
         "$H1/var/backups/amnezia-split" "$H1/run/amnezia-smart"
printf 'WAN_IF=wan0\n' > "$H1/etc/amnezia/split.env"
printf '[Interface]\n' > "$H1/etc/amnezia/amneziawg/awg0.conf"
printf '{}\n' > "$H1/var/lib/amnezia/vpn/state.json"
printf 'old\n' > "$H1/var/backups/amnezia-split/old.bak"
printf 'rt\n' > "$H1/run/amnezia-smart/marker"

run_migrate "$H1"

[ -L "$H1/etc/amnezia" ]
[ "$(readlink -f "$H1/etc/amnezia")" = "$(readlink -f "$H1/etc/smart-dpi-vpn")" ]
[ -f "$H1/etc/smart-dpi-vpn/split.env" ]
[ -f "$H1/etc/smart-dpi-vpn/awg/awg0.conf" ]
[ -L "$H1/etc/smart-dpi-vpn/amneziawg" ]
[ "$(readlink "$H1/etc/smart-dpi-vpn/amneziawg")" = "awg" ]
[ -L "$H1/var/lib/amnezia" ]
[ -f "$H1/var/lib/smart-dpi-vpn/vpn/state.json" ]
[ -L "$H1/var/backups/amnezia-split" ]
[ -f "$H1/var/backups/smart-dpi-vpn/old.bak" ]
[ -L "$H1/run/amnezia-smart" ]
[ -f "$H1/run/smart-dpi-vpn/marker" ]
[ "$(stat -c %a "$H1/var/lib/smart-dpi-vpn")" = "700" ]
[ "$(stat -c %a "$H1/var/backups/smart-dpi-vpn")" = "700" ]
[ "$(stat -c %a "$H1/etc/smart-dpi-vpn")" = "755" ]

# 2) повторный запуск идемпотентен
printf 'keep\n' > "$H1/etc/smart-dpi-vpn/keep.txt"
run_migrate "$H1"
[ -f "$H1/etc/smart-dpi-vpn/keep.txt" ]
[ -f "$H1/etc/smart-dpi-vpn/awg/awg0.conf" ]
[ -z "$(find "$H1/var/backups/smart-dpi-vpn" -maxdepth 1 -name 'legacy-conflicts-*' 2>/dev/null)" ]

# 3) конфликт старых и новых файлов: новый не затирается, старый — в conflicts
H2="$T/host2"
mkdir -p "$H2/etc/smart-dpi-vpn/awg" "$H2/etc/amnezia/amneziawg"
printf 'new\n' > "$H2/etc/smart-dpi-vpn/split.env"
printf 'old\n' > "$H2/etc/amnezia/split.env"
printf 'keep\n' > "$H2/etc/smart-dpi-vpn/awg/keep.conf"
printf 'extra\n' > "$H2/etc/amnezia/amneziawg/extra.conf"

run_migrate "$H2"

[ "$(cat "$H2/etc/smart-dpi-vpn/split.env")" = "new" ]
[ "$(cat "$H2/etc/smart-dpi-vpn/awg/keep.conf")" = "keep" ]
[ "$(cat "$H2/etc/smart-dpi-vpn/awg/extra.conf")" = "extra" ]
conflicts=$(find "$H2/var/backups/smart-dpi-vpn" -maxdepth 1 -type d -name 'legacy-conflicts-*')
[ -n "$conflicts" ]
[ "$(find "$conflicts" -type f -name 'split.env' | wc -l)" = "1" ]
[ "$(cat "$(find "$conflicts" -type f -name 'split.env')")" = "old" ]
[ -L "$H2/etc/amnezia" ]
[ -L "$H2/etc/smart-dpi-vpn/amneziawg" ]

# 4) свежая машина без старых каталогов
H3="$T/host3"
mkdir -p "$H3"
run_migrate "$H3"
[ -d "$H3/etc/smart-dpi-vpn" ] && [ -d "$H3/etc/smart-dpi-vpn/awg" ]
[ -L "$H3/etc/amnezia" ] && [ -L "$H3/etc/smart-dpi-vpn/amneziawg" ]
[ -d "$H3/var/lib/smart-dpi-vpn" ] && [ -d "$H3/var/backups/smart-dpi-vpn" ]
[ "$(stat -c %a "$H3/var/lib/smart-dpi-vpn")" = "700" ]

echo OK
