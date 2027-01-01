#!/bin/bash
# prune-old-backups.sh [backup_dir]
# Оставляет последние N файлов/каталогов каждого типа в /var/backups/smart-dpi-vpn.
# SQLite-снимков — 3; конфигов/бэкапов обновлений — 7; конфигурационных
# снимков установки — 5; каталогов preinstall/awg/vless — по 3–5.
set -u

DIR="${1:-${SDV_BACKUP_DIR:-${AMNEZIA_BACKUP_DIR:-/var/backups/smart-dpi-vpn}}}"
KEEP_SQLITE="${BACKUP_KEEP_SQLITE:-3}"
KEEP_OTHER="${BACKUP_KEEP_OTHER:-7}"
KEEP_CONFIG="${BACKUP_KEEP_CONFIG:-5}"
KEEP_DIRS="${BACKUP_KEEP_DIRS:-3}"
KEEP_VLESS="${BACKUP_KEEP_VLESS:-5}"
KEEP_PRE_V10="${BACKUP_KEEP_PRE_V10:-0}"
[ -n "$DIR" ] && [ "$DIR" != "/" ] && [ -d "$DIR" ] || exit 0

prune_files() {
    local pattern="$1" keep="$2"
    local files=() count i
    mapfile -t files < <(
        find "$DIR" -maxdepth 1 -type f -name "$pattern" -printf '%T@ %p\n' \
            2>/dev/null | sort -rn | cut -d' ' -f2-
    )
    count=${#files[@]}
    for ((i = keep; i < count; i++)); do
        rm -f -- "${files[$i]}" 2>/dev/null || true
    done
}

prune_dirs() {
    local pattern="$1" keep="$2"
    local dirs=() count i
    mapfile -t dirs < <(
        find "$DIR" -mindepth 1 -maxdepth 1 -type d -name "$pattern" \
            -printf '%T@ %p\n' 2>/dev/null | sort -rn | cut -d' ' -f2-
    )
    count=${#dirs[@]}
    for ((i = keep; i < count; i++)); do
        rm -rf -- "${dirs[$i]}" 2>/dev/null || true
    done
}

# SQLite-снимки; ручные pre-v10 снимки после перехода на schema v10 удаляются
prune_files 'zapret2-before-*.sqlite3' "$KEEP_SQLITE"
prune_files 'zapret2-pre-*.sqlite3' "$KEEP_PRE_V10"

# Старое файловое состояние и миграционные бэкапы
prune_files 'zapret2.config.*' "$KEEP_OTHER"
prune_files '*.migrated-*' "$KEEP_OTHER"
prune_files '*.before-v*' "$KEEP_OTHER"
prune_files '*.orphan-*' "$KEEP_OTHER"
prune_files 'premium.*' "$KEEP_OTHER"
prune_files 'state.json.pre-v*' "$KEEP_SQLITE"
prune_files 'hopeless.txt.pre-v*' "$KEEP_SQLITE"
prune_files 'paths-pre-*.tar.gz' "$KEEP_SQLITE"
prune_files 'smart-dpi-update.bak.*' "$KEEP_CONFIG"

# Снимки системных конфигов, которые делает install.sh
prune_files 'split.env.*' "$KEEP_CONFIG"
prune_files 'dnsmasq.conf.*' "$KEEP_CONFIG"
prune_files 'resolved.conf.*' "$KEEP_CONFIG"
prune_files 'nftables.conf.*' "$KEEP_CONFIG"
prune_files 'dhcpd.conf.*' "$KEEP_CONFIG"
prune_files 'netplan-*-*.yaml.*' "$KEEP_CONFIG"

# Каталоги установочных/сервисных бэкапов
prune_dirs 'preinstall-*' "$KEEP_DIRS"
prune_dirs 'netplan-dns-*' "$KEEP_DIRS"
prune_dirs 'awg-bin-*' "$KEEP_DIRS"
prune_dirs 'premium*' "$KEEP_DIRS"
prune_dirs 'vpn-registry-*' "$KEEP_DIRS"
prune_dirs 'legacy-conflicts-*' "$KEEP_DIRS"
prune_dirs 'legacy-stage2-*' "$KEEP_DIRS"
prune_dirs 'vless-*' "$KEEP_VLESS"
