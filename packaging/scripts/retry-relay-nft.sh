#!/bin/bash
# retry-relay-nft: перехват LAN TCP 80/443 в retry-relay (table inet retry_relay).
#
#   retry-relay-nft.sh enable | disable | apply | remove | check | status
#
# enable   — применить правила + записать «желаемое состояние» (переживает
#            перезагрузку; watchdog/загрузка восстановят перехват);
# disable  — снять правила + удалить желаемое состояние (ручное отключение);
# apply    — только применить правила (watchdog/восстановление), состояние не менять;
# remove   — только снять правила (fail-open от watchdog), состояние сохранить;
# check    — проверить синтаксис правил (nft -c, не применяет);
# status   — показать таблицу, правило INPUT и желаемое состояние.
#
# `redirect to :PORT` в prerouting отправляет пакет на LAN-адрес роутера,
# поэтому relay слушает 0.0.0.0:PORT, а в ip filter INPUT (policy drop)
# добавляется разрешающее правило только для LAN_IF; WAN-доступ закрыт.
# Перехват ставится на dstnat - 4 — после классификатора awg_split
# (dstnat - 5), поэтому пакеты с mark 0x100 (VPN-IP-цели) в relay не попадают.
# LAN_IF берётся из /etc/smart-dpi-vpn/split.env.
set -u
ENV=${RETRY_ENV:-/etc/smart-dpi-vpn/split.env}
PORT=${RETRY_RELAY_PORT:-11080}
TABLE=retry_relay
COMMENT="retry-relay"
DESIRED=${RETRY_DESIRED_FILE:-/var/lib/smart-dpi-vpn/retry-relay/intercept.enabled}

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

remove_input_rule() {
    local h
    for h in $(nft -a list chain ip filter INPUT 2>/dev/null \
        | grep -F "comment \"$COMMENT\"" \
        | sed -n 's/.*handle \([0-9][0-9]*\).*/\1/p'); do
        nft delete rule ip filter INPUT handle "$h" 2>/dev/null || true
    done
}

apply_rules() {
    nft list table inet $TABLE >/dev/null 2>&1 && nft delete table inet $TABLE
    remove_input_rule
    rules | nft -f - || return 1
    nft add rule ip filter INPUT iifname "$LAN_IF" tcp dport "$PORT" counter accept comment "$COMMENT" \
        || { nft delete table inet $TABLE 2>/dev/null; return 1; }
    return 0
}

remove_rules() {
    remove_input_rule
    nft delete table inet $TABLE 2>/dev/null || true
}

write_desired() {
    mkdir -p "$(dirname "$DESIRED")"
    printf 'enabled %s\n' "$(date -Is)" > "$DESIRED"
}

case "${1:-status}" in
    enable)
        apply_rules || { echo "не удалось включить перехват" >&2; exit 1; }
        write_desired
        echo "retry-relay: перехват LAN TCP 80/443 → порт $PORT включён (+ INPUT для $LAN_IF)"
        ;;
    disable)
        remove_rules
        rm -f "$DESIRED"
        echo "retry-relay: перехват выключен (желаемое состояние снято)"
        ;;
    apply)
        apply_rules || { echo "не удалось применить правила" >&2; exit 1; }
        echo "retry-relay: правила применены"
        ;;
    remove)
        remove_rules
        echo "retry-relay: правила сняты"
        ;;
    check)
        rules | nft -c -f - && echo "retry-relay: правила валидны (не применены)"
        ;;
    status)
        nft list table inet $TABLE 2>/dev/null || echo "retry-relay: перехват выключен"
        nft -a list chain ip filter INPUT 2>/dev/null | grep "$COMMENT" || echo "retry-relay: правила INPUT нет"
        if [ -f "$DESIRED" ]; then echo "желаемое состояние: $(cat "$DESIRED")"; else echo "желаемое состояние: выключено"; fi
        ;;
    *)
        echo "использование: $0 enable|disable|apply|remove|check|status" >&2
        exit 2
        ;;
esac
