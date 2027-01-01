#!/bin/bash
# panel-permissions: выдать non-root панели (UID/GID 10001) доступ к host-файлам.
#
# Панель в контейнере работает от пользователя 10001:10001 без capabilities.
# Скрипт запускается от root после install/update, идемпотентен и настраивает:
#   * /var/lib/zapret2 - rw (SQLite, staging, materialized-файлы);
#   * /var/lib/smart-dpi-vpn, /etc/smart-dpi-vpn, /opt/zapret2,
#     /var/backups/zapret2 - чтение через группу 10001;
#   * vpn/vpn.lock - rw для общего flock с host-скриптами;
#   * /opt/smart-dpi-vpn/{.env,secrets,certs} - доступ панели (rw для
#     .env/secrets, чтение certs);
#   * сокет /run/sdv-agent/agent.sock - 0660 root:10001.
#
# Для тестов все пути можно сдвинуть через PANEL_PERMISSIONS_ROOT.
set -u

PANEL_UID=${PANEL_UID:-10001}
PANEL_GID=${PANEL_GID:-10001}
ROOT=${PANEL_PERMISSIONS_ROOT:-}
ROOT=${ROOT%/}
DATA_ROOT=${PANEL_DATA_ROOT:-/var/lib/zapret2}
BACKUP_ROOT=${PANEL_BACKUP_ROOT:-/var/backups/zapret2}
STATE_ROOT=${PANEL_STATE_ROOT:-/var/lib/smart-dpi-vpn}
ETC_ROOT=${PANEL_ETC_ROOT:-/etc/smart-dpi-vpn}
ZAPRET_DIR=${PANEL_ZAPRET_DIR:-/opt/zapret2}
INSTALL_DIR=${PANEL_INSTALL_DIR:-/opt/smart-dpi-vpn}

die() { echo "panel-permissions: $*" >&2; exit 1; }
warn() { echo "panel-permissions: [!] $*" >&2; }

case "$PANEL_UID" in ''|*[!0-9]*) die "некорректный PANEL_UID: $PANEL_UID" ;; esac
case "$PANEL_GID" in ''|*[!0-9]*) die "некорректный PANEL_GID: $PANEL_GID" ;; esac
if [ -z "$ROOT" ] && [ "$(id -u)" != 0 ]; then
    die "нужен root (или задайте PANEL_PERMISSIONS_ROOT для теста)"
fi

path() { printf '%s%s' "$ROOT" "$1"; }

# Чтение: владелец остаётся root, группа получает r/x, каталоги - setgid,
# чтобы новые файлы, созданные root-скриптами, наследовали группу 10001.
grant_read_tree() {
    local rel="$1" target
    target=$(path "$rel")
    [ -d "$target" ] && [ ! -L "$target" ] || return 0
    chgrp -R "$PANEL_GID" "$target" 2>/dev/null || warn "chgrp $rel"
    chmod -R g+rX "$target" 2>/dev/null || warn "chmod $rel"
    find "$target" -type d -exec chmod g+s {} + 2>/dev/null || true
}

# Запись: панель становится владельцем, группа тоже имеет rw (для root-
# процессов вроде vpn-core, которые открывают SQLite/WAL как root).
grant_rw_tree() {
    local rel="$1" target
    target=$(path "$rel")
    [ -d "$target" ] && [ ! -L "$target" ] || return 0
    chown -R "$PANEL_UID:$PANEL_GID" "$target" 2>/dev/null || warn "chown $rel"
    chmod -R u+rwX,g+rwX "$target" 2>/dev/null || warn "chmod $rel"
    find "$target" -type d -exec chmod g+s {} + 2>/dev/null || true
}

# /var/lib/zapret2: SQLite + staging + materialized-файлы панели.
grant_rw_tree "$DATA_ROOT"

# Состояние Smart VPN: панель только читает (ro-mount), кроме vpn.lock.
grant_read_tree "$STATE_ROOT"
LOCK=$(path "$STATE_ROOT/vpn/vpn.lock")
if [ -e "$LOCK" ] && [ ! -L "$LOCK" ]; then
    chgrp "$PANEL_GID" "$LOCK" 2>/dev/null || warn "chgrp vpn.lock"
    chmod 0660 "$LOCK" 2>/dev/null || warn "chmod vpn.lock"
fi

# Конфиги, рантайм zapret2 и бэкапы - чтение через группу.
grant_read_tree "$ETC_ROOT"
grant_read_tree "$ZAPRET_DIR"
grant_read_tree "$BACKUP_ROOT"

# Каталог панели: .env (rw на месте), secrets (создание web_password), certs.
INSTALL_PREFIX=$(path "$INSTALL_DIR")
whence_dir=$INSTALL_PREFIX
if [ -d "$whence_dir" ]; then
    ENV_FILE="$INSTALL_PREFIX/.env"
    if [ -f "$ENV_FILE" ] && [ ! -L "$ENV_FILE" ]; then
        chgrp "$PANEL_GID" "$ENV_FILE" 2>/dev/null || warn "chgrp .env"
        chmod 0660 "$ENV_FILE" 2>/dev/null || warn "chmod .env"
    fi
    SECRETS="$INSTALL_PREFIX/secrets"
    if [ -d "$SECRETS" ] && [ ! -L "$SECRETS" ]; then
        chgrp -R "$PANEL_GID" "$SECRETS" 2>/dev/null || warn "chgrp secrets"
        chmod -R g+rX "$SECRETS" 2>/dev/null || warn "chmod secrets"
        chmod 2770 "$SECRETS" 2>/dev/null || warn "chmod secrets dir"
    fi
    CERTS="$INSTALL_PREFIX/certs"
    if [ -d "$CERTS" ] && [ ! -L "$CERTS" ]; then
        grant_read_tree "${INSTALL_DIR%/}/certs"
    fi
fi

# Сокет host-agent: панель ходит в него через группу 10001.
AGENT_DIR=$(path /run/sdv-agent)
AGENT_SOCKET="$AGENT_DIR/agent.sock"
if [ -d "$AGENT_DIR" ]; then
    chmod 0755 "$AGENT_DIR" 2>/dev/null || true
fi
if [ -e "$AGENT_SOCKET" ] && [ ! -L "$AGENT_SOCKET" ]; then
    chgrp "$PANEL_GID" "$AGENT_SOCKET" 2>/dev/null || warn "chgrp agent.sock"
    chmod 0660 "$AGENT_SOCKET" 2>/dev/null || warn "chmod agent.sock"
fi

exit 0
