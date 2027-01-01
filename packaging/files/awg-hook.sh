#!/bin/bash
# Настройка маршрутизации/NAT для failover-туннеля AmneziaWG (awg0).
# Вызывается из PostUp/PostDown в awg0.conf.
# Сеть берётся из /etc/smart-dpi-vpn/split.env (генерирует install.sh).
#
# Пути переопределяются переменными (нужно тестам, в бою не задаются):
#   AWG_ENV_FILE, AWG_CONF_FILE, AWG_STATE_DIR, AWG_TRANSPORT_FILE
set -u
ENV=${AWG_ENV_FILE:-/etc/smart-dpi-vpn/split.env}
[ -r "$ENV" ] || { echo "awg-hook: нет $ENV — запустите install.sh" >&2; exit 1; }
. "$ENV"
: "${WAN_IF:?}" "${LAN_NET:?}"

CONF=${AWG_CONF_FILE:-/etc/smart-dpi-vpn/awg/awg0.conf}
TBL=100
STATE=${AWG_STATE_DIR:-/var/lib/smart-dpi-vpn}
TRANSPORT_FILE=${AWG_TRANSPORT_FILE:-/var/lib/smart-dpi-vpn/vpn/transport}
EP_CACHE=$STATE/endpoint
EP_FULL_CACHE=$STATE/endpoint-full
ADDR_CACHE=$STATE/awg-address

mkdir -p "$STATE"

# Какой транспорт активен: vless (XRAY) или awg. При vless таблица 100
# принадлежит vless0, и поднятие awg0 не должно её перезаписывать —
# иначе рабочий XRAY-маршрут заменится на мёртвый awg0.
transport() { cat "$TRANSPORT_FILE" 2>/dev/null || echo awg; }

endpoint_full() {
    # host:port как в конфиге — по нему ловим смену сервера на том же хосте
    awk '$1=="Endpoint"{print $3; exit}' "$CONF" | tr -d '[]\r\n'
}

resolve_endpoint() {
    local host
    host=$(awk '$1=="Endpoint"{print $3}' "$CONF" | cut -d: -f1 | tr -d '[]\r')
    [ -n "$host" ] || return 1
    if [[ $host =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "$host"
    else
        getent ahostsv4 "$host" | awk '{print $1; exit}'
    fi
}

case "${1:-}" in
up)
    if [ "$(transport)" = "vless" ]; then
        logger -t awg-hook "awg0 поднят, но транспорт VLESS — маршрут/table 100 не трогаю" 2>/dev/null || true
        exit 0
    fi
    EP=$(resolve_endpoint)
    if [ -z "$EP" ]; then
        echo "awg-hook: cannot resolve endpoint" >&2
        exit 1
    fi
    OLD=$(cat "$EP_CACHE" 2>/dev/null)
    echo "$EP" > "$EP_CACHE"
    chmod 640 "$EP_CACHE" 2>/dev/null || true

    # 0. Сброс conntrack при смене выхода: внутренний адрес туннеля
    #    (у стран разные Address) ИЛИ endpoint (у ch/gl/dk адрес общий
    #    100.112.54.248, но сервер другой — по адресу смену не поймать).
    #    Нужны ВСЕ направления:
    #      --reply-dst — forwarded-потоки клиентов LAN/docker (их большинство);
    #      --orig-src / --reply-src — локальные потоки роутера;
    #      --orig-dst — входящие на прежний адрес (например, торрент-порт).
    #    Если не изменилось ни то, ни другое (обычный рестарт/ребут) —
    #    ничего не трогаем, сессии живы.
    NEW_ADDR=$(ip -4 -o addr show dev awg0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
    OLD_ADDR=$(cat "$ADDR_CACHE" 2>/dev/null)
    EP_FULL=$(endpoint_full)
    OLD_FULL=$(cat "$EP_FULL_CACHE" 2>/dev/null)
    if [ -n "$EP_FULL" ]; then
        echo "$EP_FULL" > "$EP_FULL_CACHE"
        chmod 640 "$EP_FULL_CACHE" 2>/dev/null || true
    fi

    flush=0
    [ -n "${NEW_ADDR:-}" ] && [ -n "${OLD_ADDR:-}" ] && [ "$NEW_ADDR" != "$OLD_ADDR" ] && flush=1
    [ -n "${EP_FULL:-}" ] && [ -n "${OLD_FULL:-}" ] && [ "$EP_FULL" != "$OLD_FULL" ] && flush=1
    if [ "$flush" = 1 ] && [ -n "${OLD_ADDR:-}" ] && command -v conntrack >/dev/null 2>&1; then
        conntrack -D --orig-dst  "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --orig-src  "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --reply-dst "$OLD_ADDR" >/dev/null 2>&1 || true
        conntrack -D --reply-src "$OLD_ADDR" >/dev/null 2>&1 || true
        logger -t awg-hook "conntrack flush: $OLD_ADDR -> ${NEW_ADDR:-?} (endpoint ${OLD_FULL:-?} -> ${EP_FULL:-?})" 2>/dev/null || true
    fi
    if [ -n "${NEW_ADDR:-}" ]; then
        echo "$NEW_ADDR" > "$ADDR_CACHE"
        chmod 640 "$ADDR_CACHE" 2>/dev/null || true
    fi

    # 1. Таблица 100: всё через awg0, endpoint — напрямую через WAN (иначе петля)
    ip route replace default dev awg0 table $TBL
    if [ -n "${WAN_GW:-}" ]; then
        ip route replace ${EP}/32 via $WAN_GW dev $WAN_IF table $TBL
    else
        # PPPoE/point-to-point: шлюза нет, endpoint маршрутизируем через ppp-интерфейс.
        ip route replace ${EP}/32 dev $WAN_IF table $TBL
    fi

    # 2. Правило для маркированных пакетов (split-failover, set dst_vpn -> mark 0x100)
    ip rule show 2>/dev/null | grep -q "fwmark 0x100" || \
        ip rule add pref $TBL fwmark 0x100/0x100 lookup $TBL

    # 2b. FORWARD LAN↔awg0 живёт в runtime и теряется при перезагрузке или
    #     `systemctl restart nftables`; досоздаём при каждом подъёме туннеля
    #     (drop-in nftables.service делает то же после загрузки).
    if [ -x /usr/local/sbin/ensure-main-forward.sh ] && [ -n "${LAN_IF:-}" ]; then
        /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" >/dev/null 2>&1 || true
    fi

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
    # Убираем только маршрут через awg0; при VLESS table 100 принадлежит
    # vless0, поэтому ничего не флашим.
    ip route del default dev awg0 table $TBL 2>/dev/null || true
    if [ "$(transport)" != "vless" ]; then
        ip route flush table $TBL
    fi
    iptables -t mangle -D FORWARD -o awg0 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu 2>/dev/null
    # NAT и nozapret оставляем — без туннеля они безвредны
    ;;
esac
exit 0
