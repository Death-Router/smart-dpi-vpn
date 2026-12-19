#!/bin/bash
# retry-relay-nft: включить/выключить/проверить nft-перехват LAN TCP 80/443
# в retry-relay (table inet retry_relay).
#
#   retry-relay-nft.sh enable | disable | check | status
#
# Перехват ставится в prerouting priority dstnat - 4 — ПОСЛЕ классификатора
# awg_split (dstnat - 5), поэтому пакеты с mark 0x100 (VPN-IP-цели) уже
# помечены и в relay не попадают. LAN_IF берётся из /etc/amnezia/split.env.
# Endpoint'ы туннелей исключать не требуется: LAN-клиенты к ним не ходят, а
# собственный трафик роутера (OUTPUT) в prerouting не попадает.
set -u
ENV=${RETRY_ENV:-/etc/amnezia/split.env}
PORT=${RETRY_RELAY_PORT:-11080}
TABLE=retry_relay

if [ -r "$ENV" ]; then
    # shellcheck disable=SC1090
    . "$ENV"
fi
LAN_IF=${LAN_IF:-}
[ -n "$LAN_IF" ] || { echo "ошибка: нет LAN_IF в $ENV" >&2; exit 1; }

rules() {
    cat <<EOF
table inet $TABLE {
    set lan_private {
        type ipv4_addr
        flags interval
        elements = { 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4 }
    }
    chain prerouting {
        type nat hook prerouting priority dstnat - 4; policy accept;
        iifname "$LAN_IF" meta mark & 0x100 == 0 ip daddr != @lan_private meta l4proto tcp tcp dport { 80, 443 } redirect to :$PORT
    }
}
EOF
}

case "${1:-status}" in
    enable)
        nft list table inet $TABLE >/dev/null 2>&1 && nft delete table inet $TABLE
        rules | nft -f - || { echo "не удалось включить перехват" >&2; exit 1; }
        echo "retry-relay: перехват LAN TCP 80/443 → 127.0.0.1:$PORT включён"
        ;;
    disable)
        if nft delete table inet $TABLE 2>/dev/null; then
            echo "retry-relay: перехват выключен"
        else
            echo "retry-relay: перехват и так выключен"
        fi
        ;;
    check)
        rules | nft -c -f - && echo "retry-relay: правила валидны (не применены)"
        ;;
    status)
        nft list table inet $TABLE 2>/dev/null || echo "retry-relay: перехват выключен"
        ;;
    *)
        echo "использование: $0 enable|disable|check|status" >&2
        exit 2
        ;;
esac
