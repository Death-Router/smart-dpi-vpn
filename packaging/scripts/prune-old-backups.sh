#!/bin/bash
# prune-old-backups.sh [backup_dir]
# Оставляет последние N файлов каждого типа в /var/backups/smart-dpi-vpn.
# SQLite-снапшоты крупные — храним 3; мелкие миграционные/конфиг-бэкапы — 7.
set -u

DIR="${1:-${SDV_BACKUP_DIR:-${AMNEZIA_BACKUP_DIR:-/var/backups/smart-dpi-vpn}}}"
KEEP_SQLITE="${BACKUP_KEEP_SQLITE:-3}"
KEEP_OTHER="${BACKUP_KEEP_OTHER:-7}"
[ -d "$DIR" ] || exit 0

prune_pattern() {
    local pattern="$1" keep="$2"
    local files=() count i
    mapfile -t files < <(
        find "$DIR" -maxdepth 1 -type f -name "$pattern" -printf '%T@ %p\n' \
            2>/dev/null | sort -rn | cut -d' ' -f2-
    )
    count=${#files[@]}
    for ((i = keep; i < count; i++)); do
        rm -f -- "${files[$i]}"
    done
}

prune_pattern 'zapret2-before-*.sqlite3' "$KEEP_SQLITE"
prune_pattern 'zapret2.config.*' "$KEEP_OTHER"
prune_pattern '*.migrated-*' "$KEEP_OTHER"
prune_pattern '*.before-v*' "$KEEP_OTHER"
prune_pattern '*.orphan-*' "$KEEP_OTHER"
prune_pattern 'premium.*' "$KEEP_OTHER"
