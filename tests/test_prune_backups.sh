#!/bin/bash
# Тест prune-old-backups.sh: ретеншн новых и старых типов бэкапов.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PRUNE="$ROOT/packaging/scripts/prune-old-backups.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

make_files() {
    local prefix="$1" suffix="$2" count="$3" i f
    for ((i = 1; i <= count; i++)); do
        f="$T/${prefix}${i}${suffix}"
        : > "$f"
        touch -d "2020-01-$(printf '%02d' "$i") 00:00:00" "$f"
    done
}

make_dirs() {
    local prefix="$1" count="$2" i d
    for ((i = 1; i <= count; i++)); do
        d="$T/${prefix}${i}"
        mkdir -p "$d"
        touch -d "2020-02-$(printf '%02d' "$i") 00:00:00" "$d"
    done
}

make_files 'zapret2-pre-2026-' '.sqlite3' 4
make_files 'zapret2-before-2026-' '.sqlite3' 5
make_files 'zapret2.config.' '' 10
make_files 'state.json.pre-v10-' '' 4
make_files 'split.env.' '' 8
make_files 'paths-pre-9.8.0-' '.tar.gz' 4
make_files 'hopeless.txt.pre-v10-' '' 4

make_dirs 'netplan-dns-' 5
make_dirs 'awg-bin-' 4
make_dirs 'premium-' 4
make_dirs 'legacy-conflicts-' 5
make_dirs 'legacy-stage2-' 5
make_dirs 'preinstall-' 4

SDV_BACKUP_DIR="$T" bash "$PRUNE"

count() { find "$T" -maxdepth 1 "$@" | wc -l; }
[ "$(count -type f -name 'zapret2-pre-2026-*.sqlite3')" = 0 ]
[ "$(count -type f -name 'zapret2-before-2026-*.sqlite3')" = 3 ]
[ "$(count -type f -name 'zapret2.config.*')" = 7 ]
[ "$(count -type f -name 'state.json.pre-v10-*')" = 3 ]
[ "$(count -type f -name 'hopeless.txt.pre-v10-*')" = 3 ]
[ "$(count -type f -name 'split.env.*')" = 5 ]
[ "$(count -type f -name 'paths-pre-9.8.0-*.tar.gz')" = 3 ]
[ "$(count -type d -name 'netplan-dns-*')" = 3 ]
[ "$(count -type d -name 'awg-bin-*')" = 3 ]
[ "$(count -type d -name 'premium-*')" = 3 ]
[ "$(count -type d -name 'legacy-conflicts-*')" = 3 ]
[ "$(count -type d -name 'legacy-stage2-*')" = 3 ]
[ "$(count -type d -name 'preinstall-*')" = 3 ]

echo OK
