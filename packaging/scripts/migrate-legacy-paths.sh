#!/bin/bash
# migrate-legacy-paths: перенос старых путей /etc/amnezia, /var/lib/amnezia,
# /var/backups/amnezia-split в неймспейс smart-dpi-vpn (совместимый этап 1).
#
# Старые пути остаются симлинками на новые, чтобы старые скрипты/юниты и
# откат на предыдущую версию продолжали работать. Скрипт идемпотентен.
set -eu

ROOT="${MIGRATE_ROOT:-}"
ROOT="${ROOT%/}"
[ "$(id -u)" = 0 ] || [ -n "$ROOT" ] || {
    echo "migrate-legacy-paths: нужен root" >&2
    exit 1
}

ETC_NEW="$ROOT/etc/smart-dpi-vpn"
ETC_OLD="$ROOT/etc/amnezia"
VAR_NEW="$ROOT/var/lib/smart-dpi-vpn"
VAR_OLD="$ROOT/var/lib/amnezia"
BAK_NEW="$ROOT/var/backups/smart-dpi-vpn"
BAK_OLD="$ROOT/var/backups/amnezia-split"
RUN_NEW="$ROOT/run/smart-dpi-vpn"
RUN_OLD="$ROOT/run/amnezia-smart"
STAMP=$(date +%Y%m%d-%H%M%S)

log() { [ "${MIGRATE_QUIET:-0}" = 1 ] || echo "[*] paths: $*"; }

backup_conflict() {
    local src="$1" name="$2"
    mkdir -p "$BAK_NEW/legacy-conflicts-$STAMP"
    if [ -e "$BAK_NEW/legacy-conflicts-$STAMP/$name" ] || [ -L "$BAK_NEW/legacy-conflicts-$STAMP/$name" ]; then
        name="${name}.$$"
    fi
    mv "$src" "$BAK_NEW/legacy-conflicts-$STAMP/$name"
}

# Перенести содержимое old в new, не затирая уже существующие файлы new.
merge_dir_into() {
    local old="$1" new="$2" entry name
    [ -d "$old" ] || return 0
    mkdir -p "$new"
    shopt -s dotglob nullglob
    for entry in "$old"/*; do
        name=$(basename "$entry")
        if [ ! -e "$new/$name" ] && [ ! -L "$new/$name" ]; then
            mv "$entry" "$new/$name"
        elif [ -d "$entry" ] && [ ! -L "$entry" ] && [ -d "$new/$name" ] && [ ! -L "$new/$name" ]; then
            merge_dir_into "$entry" "$new/$name"
            rmdir "$entry" 2>/dev/null || true
        else
            backup_conflict "$entry" "$name"
        fi
    done
    shopt -u dotglob nullglob
    rmdir "$old" 2>/dev/null || true
}

# Переместить каталог old в new; при уже существующем new — аккуратно слить.
migrate_dir() {
    local old="$1" new="$2"
    if [ -L "$old" ]; then
        # Уже симлинк: создаём цель, если её нет, и не трогаем чужую ссылку.
        mkdir -p "$new"
        return 0
    fi
    if [ -d "$old" ]; then
        if [ ! -e "$new" ] && [ ! -L "$new" ]; then
            mv "$old" "$new"
        elif [ -d "$new" ] && [ -z "$(ls -A "$new" 2>/dev/null || true)" ]; then
            rmdir "$new"
            mv "$old" "$new"
        else
            merge_dir_into "$old" "$new"
            rmdir "$old" 2>/dev/null || true
        fi
    fi
    mkdir -p "$new"
    if [ ! -e "$old" ] && [ ! -L "$old" ]; then
        ln -s "$new" "$old"
    fi
}

# 1) /etc/amnezia -> /etc/smart-dpi-vpn (+ /etc/smart-dpi-vpn/awg для AWG)
migrate_dir "$ETC_OLD" "$ETC_NEW"

# В новых путях каталог AWG называется awg; amneziawg остаётся совместимым
# алиасом, потому что awg-quick из upstream ищет /etc/amnezia/amneziawg/*.conf.
if [ -d "$ETC_NEW/amneziawg" ] && [ ! -L "$ETC_NEW/amneziawg" ]; then
    if [ ! -e "$ETC_NEW/awg" ] && [ ! -L "$ETC_NEW/awg" ]; then
        mv "$ETC_NEW/amneziawg" "$ETC_NEW/awg"
    else
        merge_dir_into "$ETC_NEW/amneziawg" "$ETC_NEW/awg"
        rmdir "$ETC_NEW/amneziawg" 2>/dev/null || rm -rf "$ETC_NEW/amneziawg"
    fi
fi
mkdir -p "$ETC_NEW/awg"
if [ ! -e "$ETC_NEW/amneziawg" ] && [ ! -L "$ETC_NEW/amneziawg" ]; then
    ln -s awg "$ETC_NEW/amneziawg"
fi

# 2) /var/lib/amnezia -> /var/lib/smart-dpi-vpn
migrate_dir "$VAR_OLD" "$VAR_NEW"

# 3) /var/backups/amnezia-split -> /var/backups/smart-dpi-vpn
migrate_dir "$BAK_OLD" "$BAK_NEW"

# 4) /run/amnezia-smart -> /run/smart-dpi-vpn (если старый каталог был)
if [ -e "$RUN_OLD" ] || [ -L "$RUN_OLD" ]; then
    migrate_dir "$RUN_OLD" "$RUN_NEW"
fi
mkdir -p "$RUN_NEW"
# На свежей машине каталоги создаются здесь же: секреты/бэкапы — только root.
chmod 700 "$VAR_NEW" "$BAK_NEW" 2>/dev/null || true
chmod 755 "$ETC_NEW" 2>/dev/null || true

log "готово: $ETC_NEW, $VAR_NEW, $BAK_NEW"
