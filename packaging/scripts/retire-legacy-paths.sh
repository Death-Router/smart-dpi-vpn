#!/bin/bash
# retire-legacy-paths: этап 2 (10.0.0) — убрать совместимые симлинки
# этапа 1 и legacy-файлы после переезда в неймспейс smart-dpi-vpn.
# Идемпотентен. Старые файлы не удаляются безвозвратно — переносятся в
# /var/backups/smart-dpi-vpn/legacy-stage2-<метка>/.
set -eu

ROOT="${RETIRE_ROOT:-}"
ROOT="${ROOT%/}"
[ "$(id -u)" = 0 ] || [ -n "$ROOT" ] || {
    echo "retire-legacy-paths: нужен root" >&2
    exit 1
}

ETC_NEW="$ROOT/etc/smart-dpi-vpn"
VAR_NEW="$ROOT/var/lib/smart-dpi-vpn"
BAK_NEW="$ROOT/var/backups/smart-dpi-vpn"
ETC_UNITS="$ROOT/etc/systemd/system"
USBIN="$ROOT/usr/local/sbin"
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$BAK_NEW/legacy-stage2-$STAMP"

log() { [ "${RETIRE_QUIET:-0}" = 1 ] || echo "[*] retire: $*"; }

# Legacy-юниты/скрипты удалённых функций (Amnezia Premium, vpn-smart, старый
# пул). Оставшиеся с прежних установок таймеры пересоздают /var/lib/amnezia
# и /etc/amnezia после удаления симлинков этапа 2 — поэтому сначала гасим и
# убираем их, а уже затем чистим пути. Список фиксированный: чужие юниты не
# трогаем.
LEGACY_UNITS="
vpn-probe.service vpn-probe.timer
premium-refresh.service premium-refresh.timer
premium-ping.service premium-ping.timer
premium-collect.service premium-collect.timer
vpn-smart.service vpn-smart.timer
"
LEGACY_SCRIPTS="
awg-select.sh probe-servers.sh pool-export.sh pool-import.sh
premium-switch.sh premium-failover.sh premium_fetch.py
premium-ping.sh premium-refresh.sh premium-collect.sh
vpn-smart.sh
"

cleanup_legacy_units() {
    local unit unit_file want removed_units=0 removed_scripts=0
    [ -d "$ETC_UNITS" ] || mkdir -p "$ETC_UNITS" 2>/dev/null || true
    for unit in $LEGACY_UNITS; do
        unit_file="$ETC_UNITS/$unit"
        if [ -z "$ROOT" ] && command -v systemctl >/dev/null 2>&1; then
            systemctl disable --now "$unit" >/dev/null 2>&1 || true
            systemctl stop "$unit" >/dev/null 2>&1 || true
            systemctl disable "$unit" >/dev/null 2>&1 || true
        fi
        if [ -e "$unit_file" ] || [ -L "$unit_file" ] || [ -d "$unit_file.d" ]; then
            rm -f -- "$unit_file"
            rm -rf -- "$unit_file.d"
            removed_units=$((removed_units + 1))
        fi
        for want in "$ETC_UNITS"/*/"$unit"; do
            if [ -L "$want" ] || [ -e "$want" ]; then
                rm -f -- "$want"
            fi
        done
    done
    if [ -d "$USBIN" ]; then
        for unit in $LEGACY_SCRIPTS; do
            if [ -e "$USBIN/$unit" ] || [ -L "$USBIN/$unit" ]; then
                rm -f -- "$USBIN/$unit"
                removed_scripts=$((removed_scripts + 1))
            fi
        done
    fi
    if [ "$removed_units" -gt 0 ] || [ "$removed_scripts" -gt 0 ]; then
        log "удалены legacy-юниты Premium/vpn-smart: $removed_units, скрипты: $removed_scripts"
    fi
    if [ -z "$ROOT" ] && command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload >/dev/null 2>&1 || true
    fi
}

remove_link() {
    local link="$1" target="$2"
    [ -L "$link" ] || return 0
    local resolved want
    resolved=$(readlink -f "$link" 2>/dev/null || true)
    want=$(readlink -f "$target" 2>/dev/null || true)
    if [ -n "$want" ] && [ "$resolved" = "$want" ]; then
        rm -f -- "$link"
        log "удалён симлинк $link"
    else
        log "оставляю $link (указывает не на $target)"
    fi
}

backup_file() {
    local src="$1"
    [ -e "$src" ] || [ -L "$src" ] || return 0
    if [ -L "$src" ]; then
        rm -f -- "$src"
        log "удалён симлинк $src"
        return 0
    fi
    mkdir -p "$BACKUP"
    chmod 700 "$BAK_NEW" "$BACKUP" 2>/dev/null || true
    mv -- "$src" "$BACKUP/$(basename "$src")"
    log "legacy-файл $src перенесён в $BACKUP"
}

# Настоящий каталог/файл на legacy-пути (например, пересозданный старым
# таймером /var/lib/amnezia) переносим в бэкап с сохранением относительного
# пути, чтобы не удалять без следа.
backup_legacy_path() {
    local src="$1" rel dest
    [ -e "$src" ] || return 0
    [ ! -L "$src" ] || return 0
    rel="${src#"$ROOT"/}"
    dest="$BACKUP/$rel"
    mkdir -p "$(dirname "$dest")"
    chmod 700 "$BAK_NEW" "$BACKUP" 2>/dev/null || true
    mv -- "$src" "$dest"
    log "legacy-путь $src перенесён в $dest"
}

# 0) Legacy-юниты/скрипты Premium/vpn-smart — до чистки путей.
cleanup_legacy_units

# 1) Совместимые симлинки старых путей (этап 1)
remove_link "$ROOT/etc/amnezia" "$ETC_NEW"
remove_link "$ROOT/var/lib/amnezia" "$VAR_NEW"
remove_link "$ROOT/var/backups/amnezia-split" "$BAK_NEW"
remove_link "$ROOT/run/amnezia-smart" "$ROOT/run/smart-dpi-vpn"
# Внутренний алиас amneziawg -> awg нужен был исходному awg-quick;
# с 9.8.2 awg-quick пропатчен на /etc/smart-dpi-vpn/awg/.
remove_link "$ETC_NEW/amneziawg" "$ETC_NEW/awg"

# 2) Новый lock-файл и удаление старого state.json.lock
if [ -d "$VAR_NEW/vpn" ]; then
    [ -e "$VAR_NEW/vpn/vpn.lock" ] || install -m 0660 /dev/null "$VAR_NEW/vpn/vpn.lock"
    if [ -e "$VAR_NEW/vpn/state.json.lock" ] || [ -L "$VAR_NEW/vpn/state.json.lock" ]; then
        rm -f -- "$VAR_NEW/vpn/state.json.lock"
        log "удалён старый lock $VAR_NEW/vpn/state.json.lock"
    fi
fi

# 3) Legacy-файлы: не удаляем, а убираем в бэкап — только если SQLite уже
#    schema v10 (иначе миграция v9→v10 ещё может их прочитать).
db_ready() {
    local db="$1"
    [ -f "$db" ] || return 1
    command -v python3 >/dev/null 2>&1 || return 1
    python3 - "$db" <<'PY'
import json
import sqlite3
import sys

try:
    conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
        ).fetchone()
        marker = conn.execute(
            "SELECT value_json FROM vpn_core_runtime WHERE key = 'storage'"
        ).fetchone()
        ok = bool(
            row and int(row[0]) >= 10 and marker
            and json.loads(str(marker[0])) == "sqlite"
        )
    finally:
        conn.close()
except Exception:
    ok = False
raise SystemExit(0 if ok else 1)
PY
}
if db_ready "$ROOT/var/lib/zapret2/zapret2.sqlite3"; then
    # Пересозданные legacy-каталоги после удаления симлинков: сохраняем в
    # бэкап только при готовой SQLite v10 (на старом слое это ещё живые данные).
    backup_legacy_path "$ROOT/etc/amnezia"
    backup_legacy_path "$ROOT/var/lib/amnezia"
    backup_legacy_path "$ROOT/var/backups/amnezia-split"
    backup_file "$VAR_NEW/vpn/state.json"
    backup_file "$ETC_NEW/hopeless.txt"
elif [ -e "$VAR_NEW/vpn/state.json" ] || [ -e "$ETC_NEW/hopeless.txt" ]; then
    log "SQLite ещё не schema v10/storage=sqlite - legacy-файлы оставлены"
fi

# 4) Установленный ранее migrate-legacy-paths.sh больше не нужен
if [ -e "$ROOT/usr/local/sbin/migrate-legacy-paths.sh" ]; then
    rm -f -- "$ROOT/usr/local/sbin/migrate-legacy-paths.sh"
    log "удалён /usr/local/sbin/migrate-legacy-paths.sh"
fi

log "готово"
