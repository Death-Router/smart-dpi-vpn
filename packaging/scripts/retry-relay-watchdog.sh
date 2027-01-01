#!/bin/bash
# retry-relay-watchdog: сторож перехвата retry-relay (fail-open).
#
# Запускается таймером каждые 10 с (и при загрузке). Логика:
#  - есть «желаемое состояние» (intercept.enabled) — иначе ничего не делаем;
#  - relay не active или не слушает порт → снять перехват (fail-open:
#    LAN TCP 80/443 снова идут напрямую), желаемое состояние сохранить;
#  - relay снова здоров → вернуть перехват (после 2 подряд здоровых проверок,
#    если до этого был auto-off; сразу — при загрузке/пропаже таблицы);
#  - таблица/правило INPUT пропали (reload nftables, reboot) → применить заново.
#
# Переменные для тестов: WATCHDOG_STATE_DIR, RETRY_DESIRED_FILE,
# RETRY_NFT_BIN, RETRY_RELAY_PORT, WATCHDOG_RELAY_UNIT.
set -u
UNIT=${WATCHDOG_RELAY_UNIT:-retry-relay}
PORT=${RETRY_RELAY_PORT:-11080}
NFT=${RETRY_NFT_BIN:-/usr/local/sbin/retry-relay-nft.sh}
DESIRED=${RETRY_DESIRED_FILE:-/var/lib/smart-dpi-vpn/retry-relay/intercept.enabled}
STATE_DIR=${WATCHDOG_STATE_DIR:-/run/retry-relay-watchdog}
TABLE=retry_relay
COMMENT="retry-relay"
mkdir -p "$STATE_DIR" 2>/dev/null || true

log() { logger -t retry-relay-watchdog "$*" 2>/dev/null || true; echo "$*"; }

healthy=0
if systemctl is-active --quiet "$UNIT" 2>/dev/null \
   && ss -lnt 2>/dev/null | grep -qE "[:.]${PORT}[[:space:]]"; then
    healthy=1
fi
desired=0
[ -f "$DESIRED" ] && desired=1
table=0
nft list table inet $TABLE >/dev/null 2>&1 && table=1
input=0
nft -a list chain ip filter INPUT 2>/dev/null | grep -qF "comment \"$COMMENT\"" && input=1
intercept=$((table && input))

ok_count=$(cat "$STATE_DIR/ok_count" 2>/dev/null || echo 0)
auto_off=$(cat "$STATE_DIR/auto_off" 2>/dev/null || echo 0)
action="none"

if [ "$desired" = 1 ] && [ "$healthy" = 0 ]; then
    if [ "$intercept" = 1 ]; then
        if "$NFT" remove >/dev/null 2>&1; then
            action="removed_fail_open"
            log "relay недоступен (unit/порт $PORT) — перехват снят (fail-open)"
        else
            action="remove_failed"
            log "ОШИБКА: не удалось снять перехват при недоступном relay"
        fi
    else
        action="wait_relay"
    fi
    echo 1 > "$STATE_DIR/auto_off"
    echo 0 > "$STATE_DIR/ok_count"
elif [ "$desired" = 1 ] && [ "$healthy" = 1 ]; then
    if [ "$intercept" = 1 ]; then
        if [ "$auto_off" = 1 ]; then
            log "relay снова здоров — перехват активен"
        fi
        echo 0 > "$STATE_DIR/auto_off"
        echo 0 > "$STATE_DIR/ok_count"
        action="ok"
    elif [ "$auto_off" = 1 ]; then
        ok_count=$((ok_count + 1))
        echo "$ok_count" > "$STATE_DIR/ok_count"
        if [ "$ok_count" -ge 2 ]; then
            if "$NFT" apply >/dev/null 2>&1; then
                action="reapplied"
                log "relay восстановлен (2 проверки подряд) — перехват включён"
                echo 0 > "$STATE_DIR/auto_off"
                echo 0 > "$STATE_DIR/ok_count"
            else
                action="apply_failed"
                log "ОШИБКА: не удалось вернуть перехват"
            fi
        else
            action="waiting_healthy"
        fi
    else
        if "$NFT" apply >/dev/null 2>&1; then
            action="applied"
            log "перехват включён/восстановлен (желаемое состояние + relay здоров)"
        else
            action="apply_failed"
            log "ОШИБКА: не удалось применить перехват"
        fi
    fi
fi

printf '{"ts": %s, "healthy": %s, "desired": %s, "table": %s, "input": %s, "auto_off": %s, "ok_count": %s, "action": "%s"}\n' \
    "$(date +%s)" "$healthy" "$desired" "$table" "$input" "$auto_off" "$ok_count" "$action" \
    > "$STATE_DIR/state.json" 2>/dev/null || true
exit 0
