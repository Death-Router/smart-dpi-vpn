#!/bin/bash
# Настройка маршрутизации/NAT для failover-туннеля AmneziaWG (awg0).
# Вызывается из PostUp/PostDown в awg0.conf.
# Сеть берётся из /etc/amnezia/split.env (генерирует install.sh).
set -u
ENV=/etc/amnezia/split.env
[ -r "$ENV" ] || { echo "awg-hook: нет $ENV — запустите install.sh" >&2; exit 1; }
. "$ENV"
: "${WAN_IF:?}" "${WAN_GW:?}" "${LAN_NET:?}"

CONF=/etc/amnezia/amneziawg/awg0.conf
TBL=100
EP_CACHE=/var/lib/amnezia/endpoint
ADDR_CACHE=/var/lib/amnezia/awg-address

mkdir -p /var/lib/amneziawg

resolve_endpoint() {
    local host
    host=$(awk '$1=="Endpoint"{print $3}' "$CONF" | cut -d: -f1 | tr -d '[]')
    [ -n "$host" ] || return 1
    if [[ $host =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "$host"
    else
        getent ahostsv4 "$host" | awk '{print $1; exit}'
    fi
}

case "${1:-}" in
up)
    EP=$(resolve_endpoint)
    if [ -z "$EP" ]; then
        echo "awg-hook: cannot resolve endpoint" >&2
        exit 1
    fi
    OLD=$(cat "$EP_CACHE" 2>/dev/null)
    echo "$EP" > "$EP_CACHE"

    # 0. При смене внутреннего адреса туннеля (в пуле у стран разные Address)
    #    сбрасываем conntrack на прежний адрес. Нужны ВСЕ направления:
    #      --reply-dst — forwarded-потоки клиентов LAN/docker (их большинство);
    #      --orig-src / --reply-src — локальные потоки роутера;
    #      --orig-dst — входящие на прежний адрес (например, торрент-порт).
    #    Если адрес не изменился (обычный рестарт/ребут) — ничего не трогаем.
    NEW_ADDR=$(ip -4 -o addr show dev awg0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
    OLD_ADDR=$(cat "$ADDR_CACHE" 2>/dev/null)
    if [ -n "${NEW_ADDR:-}" ] && [ -n "${OLD_ADDR:-}" ] && \
       [ "$NEW_ADDR" != "$OLD_ADDR" ] && command -v conntrack >/dev/null 2>&1; then
        conntrack -D --orig-dst  "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --orig-src  "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --reply-dst "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --reply-src "$OLD_ADDR" >/dev/null 2>&1 || true
        logger -t awg-hook "conntrack flush: $OLD_ADDR -> $NEW_ADDR" 2>/dev/null || true
    fi
    [ -n "${NEW_ADDR:-}" ] && echo "$NEW_ADDR" > "$ADDR_CACHE"

    # 1. Таблица 100: всё через awg0, endpoint — напрямую через WAN (иначе петля)
    ip route replace default dev awg0 table $TBL
    ip route replace ${EP}/32 via $WAN_GW dev $WAN_IF table $TBL

    # 2. Правило для маркированных пакетов (split-failover, set dst_vpn -> mark 0x100)
    ip rule show 2>/dev/null | grep -q "fwmark 0x100" || \
        ip rule add pref $TBL fwmark 0x100/0x100 lookup $TBL

    # 3. MSS-clamp для TCP внутри туннеля (идемпотентно)
    iptables -t mangle -C FORWARD -o awg0 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu 2>/dev/null || \
        iptables -t mangle -A FORWARD -o awg0 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu

    # 4. NAT LAN -> awg0 (дублируется в table inet awg_split; здесь для
    #    роутеров, где masquerade живёт в пользовательской цепочке)
    if nft list chain ip router postrouting >/dev/null 2>&1; then
        nft list chain ip router postrouting 2>/dev/null | grep -q '"awg0"' || \
            nft add rule ip router postrouting ip saddr $LAN_NET oifname "awg0" counter masquerade
    fi

    # 4b. Исключения zapret2: endpoint + Telegram (независимо от IPSET_HOOK)
    if [ -x /usr/local/sbin/zapret2-excludes.sh ]; then
        /usr/local/sbin/zapret2-excludes.sh
    fi
    # 5. Исключаем endpoint из дурения zapret2 (nfset nozapret в table inet zapret2)
    if nft list table inet zapret2 >/dev/null 2>&1; then
        nft list set inet zapret2 nozapret 2>/dev/null | grep -q "$EP" || \
            nft add element inet zapret2 nozapret { $EP }
        if [ -n "$OLD" ] && [ "$OLD" != "$EP" ]; then
            nft delete element inet zapret2 nozapret { $OLD } 2>/dev/null
        fi
    fi
    ;;
down)
    ip route flush table $TBL
    iptables -t mangle -D FORWARD -o awg0 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu 2>/dev/null
    # NAT и nozapret оставляем — без туннеля они безвредны
    ;;
esac
exit 0
