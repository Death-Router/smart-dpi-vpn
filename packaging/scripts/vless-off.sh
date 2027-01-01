#!/bin/bash
# vless-off: выключить VLESS-транспорт и вернуться на AmneziaWG.
#
# Останавливает sing-box, снимает маршрут table 100 -> vless0 и правила
# LAN<->vless0 в основной FORWARD, пишет transport=awg и поднимает amneziawg.
set -u
STATE=${VLESS_STATE:-/var/lib/smart-dpi-vpn/vless}
TRANSPORT_FILE=${VPN_TRANSPORT_FILE:-/var/lib/smart-dpi-vpn/vpn/transport}
UNIT=vless-client
BAK_ROOT=/var/backups/smart-dpi-vpn

log() { logger -t vless-switch "$*" 2>/dev/null || true; echo "$*"; }
[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }

transport=$(cat "$TRANSPORT_FILE" 2>/dev/null || echo awg)
if [ "$transport" != vless ]; then
    echo "VLESS и так не активен (transport=$transport)"
    exit 0
fi

LAN_IF=${LAN_IF:-}
if [ -z "$LAN_IF" ] && [ -r /etc/smart-dpi-vpn/split.env ]; then
    # shellcheck disable=SC1091
    . /etc/smart-dpi-vpn/split.env
    LAN_IF=${LAN_IF:-}
fi

systemctl stop "$UNIT" 2>/dev/null || true
sleep 1

# table 100: убрать только наш vless-маршрут
if ip route show table 100 2>/dev/null | grep -q 'dev vless0'; then
    ip route del default dev vless0 table 100 2>/dev/null || true
    log "маршрут default dev vless0 убран из table 100"
fi

if [ -x /usr/local/sbin/ensure-main-forward.sh ] && [ -n "$LAN_IF" ]; then
    /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" "$BAK_ROOT" --iface vless0 --remove || true
fi

echo awg > "$TRANSPORT_FILE"
chmod 640 "$TRANSPORT_FILE" 2>/dev/null || true
log "транспорт переключён обратно на AmneziaWG"

# amneziawg поднимет awg-hook, который вернёт маршрут и NAT в table 100
systemctl enable amneziawg >/dev/null 2>&1 || true
systemctl disable vless-client >/dev/null 2>&1 || true
# restart, а не start: если amneziawg уже был запущен вручную при активном
# XRAY (awg-hook тогда не трогал table 100), start ничего не сделает и
# маршрут остался бы на vless0. restart гарантированно прогонит hook up.
systemctl restart amneziawg 2>/dev/null || log "предупреждение: amneziawg не запустился"
sleep 1
logger -t vless-switch "VLESS выключен, amneziawg: $(systemctl is-active amneziawg 2>/dev/null)" 2>/dev/null || true
exit 0
