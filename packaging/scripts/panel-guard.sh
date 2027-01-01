#!/bin/bash
# panel-guard: закрыть панель smart-dpi-vpn от доступа с WAN-интерфейса.
#
# Docker публикует порт панели (WEB_PORT) через DNAT в ip nat DOCKER — трафик
# к контейнеру идёт мимо INPUT (policy drop), поэтому пакет с WAN к
# <WEB_BIND>:<порт> доходит до панели даже при привязке к LAN-IP. Правило
# режет tcp dport WEB_PORT на WAN-интерфейсе ДО DNAT (filter prerouting
# priority dstnat - 10 раньше nat dstnat - 100).
#
#   panel-guard.sh apply   — создать/обновить /etc/nftables.d/15-sddpi-guard.nft и загрузить
#   panel-guard.sh remove  — удалить таблицу и файл
#   panel-guard.sh check   — 0: панель не опубликована или правило на месте
set -u
GUARD_FILE=${PANEL_GUARD_FILE:-/etc/nftables.d/15-sddpi-guard.nft}
ENV_FILE=${PANEL_ENV_FILE:-/opt/smart-dpi-vpn/.env}
SPLIT_ENV_FILE=${SPLIT_ENV_FILE:-/etc/smart-dpi-vpn/split.env}

log() { echo "panel-guard: $*"; }

panel_published() {
    [ -r "$ENV_FILE" ] && grep -qE '^WEB_PORT=' "$ENV_FILE"
}

detect_wan_if() {
    local wan=""
    if [ -r "$SPLIT_ENV_FILE" ]; then
        wan=$(grep -E '^WAN_IF=' "$SPLIT_ENV_FILE" 2>/dev/null | tail -n1 \
            | cut -d= -f2 | cut -d'#' -f1 | tr -d ' \r')
    fi
    if [ -z "$wan" ]; then
        wan=$(ip route show default 2>/dev/null \
            | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')
    fi
    printf '%s' "$wan"
}

detect_port() {
    local port=""
    if [ -r "$ENV_FILE" ]; then
        port=$(grep -E '^WEB_PORT=' "$ENV_FILE" 2>/dev/null | tail -n1 \
            | cut -d= -f2 | cut -d'#' -f1 | tr -cd '0-9')
    fi
    printf '%s' "${port:-8090}"
}

render_rule() { # $1 = wan_if, $2 = port
    cat <<EOF
# Сгенерировано panel-guard.sh (smart-dpi-vpn): панель недоступна с WAN ($1:$2).
# Docker DNAT опубликованного порта идёт мимо INPUT — режем до DNAT.
destroy table inet sddpi_guard
table inet sddpi_guard {
	chain prerouting {
		type filter hook prerouting priority dstnat - 10; policy accept;
		iifname "$1" tcp dport $2 counter drop
	}
}
EOF
}

cmd_apply() {
    [ "$(id -u)" = 0 ] || { echo "panel-guard: нужен root" >&2; return 1; }
    if ! panel_published; then
        log "панель не опубликована ($ENV_FILE) — правило не нужно"
        return 0
    fi
    if ! command -v nft >/dev/null 2>&1; then
        log "nft не найден — пропускаю"
        return 0
    fi
    local wan port
    wan=$(detect_wan_if)
    [ -n "$wan" ] || { log "WAN-интерфейс не определён — пропускаю"; return 0; }
    port=$(detect_port)
    mkdir -p "$(dirname "$GUARD_FILE")" || return 1
    render_rule "$wan" "$port" > "$GUARD_FILE" || return 1
    chmod 0644 "$GUARD_FILE" 2>/dev/null || true
    nft -f "$GUARD_FILE" || { log "не удалось загрузить $GUARD_FILE"; return 1; }
    log "панель закрыта с WAN: iifname $wan tcp dport $port drop ($GUARD_FILE)"
}

cmd_remove() {
    [ "$(id -u)" = 0 ] || return 1
    if command -v nft >/dev/null 2>&1; then
        nft delete table inet sddpi_guard 2>/dev/null || true
    fi
    rm -f "$GUARD_FILE"
    log "правило снято"
}

cmd_check() {
    # Панель не опубликована — закрывать нечего.
    panel_published || return 0
    local wan port
    wan=$(detect_wan_if)
    port=$(detect_port)
    [ -n "$wan" ] || return 0
    [ -r "$GUARD_FILE" ] || return 1
    grep -q "iifname \"$wan\" tcp dport $port" "$GUARD_FILE" || return 1
    nft list table inet sddpi_guard 2>/dev/null \
        | grep -q "iifname \"$wan\" tcp dport $port" || return 1
    return 0
}

case "${1:-}" in
    apply) cmd_apply ;;
    remove) cmd_remove ;;
    check) cmd_check ;;
    *) sed -n '2,12p' "$0"; exit 2 ;;
esac
