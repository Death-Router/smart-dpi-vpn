#!/bin/bash
# vpn-smart: TSPU-детектор + инфра-защиты Smart VPN.
# Один скрипт, один таймер (30 с), один сет dst_vpn.
#
# Логика цикла:
#   1. GW-канарейка: шлюз апстрима down → откат TSPU-блоков на прямой канал
#   2. Проверка туннеля: telegram.org через awg0 down → рестарт туннеля,
#      повторно → ротация сервера (awg-select next)
#   3. TSPU-детектор: conntrack безответные коннекты → домен →
#      два пути (прямой + VPN) → dst_vpn или безнадёжные
#   4. Возврат: TSPU-блоки, ставшие доступными напрямую → снять с VPN
#   5. TTL: безнадёжные и pure IP снимаются по времени
#   6. nozapret: endpoint всегда в исключениях дурения
set -u
# Пути перекрываемы переменными окружения — это нужно автотестам.
ENV=${VPN_SMART_ENV:-/etc/amnezia/split.env}
[ -r "$ENV" ] || { echo "vpn-smart: нет $ENV — запустите install.sh" >&2; exit 0; }
. "$ENV"
: "${WAN_IF:?}" "${WAN_GW:?}"
VPN_IF=awg0

# --- тайминги и пороги ---
GW_TIMEOUT=2          # сек на пинг шлюза
HEALTH_URL="https://www.telegram.org/"
HEALTH_TIMEOUT=12
HEALTH_FAIL_N=2       # циклов подряд без выхода через туннель до рестарта/ротации
TSPU_FAIL_N=2         # циклов с висящим коннектом до статуса кандидата
TSPU_OK_N=3           # удачных проб подряд для возврата на прямой канал
BARE_FAIL_N=5         # циклов для Tier 2 (pure IP) — выше, чтобы случайные IP не уезжали
HOPELESS_VPNN=3       # циклов подряд «VPN тоже down» до безнадёжных
TSPU_TTL=21600        # жизнь TSPU-блока без обновления (6 ч)
BARE_TTL=3600         # жизнь pure IP (1 ч)
HOPELESS_TTL=86400    # жизнь авто-безнадёжных (24 ч)
TSPU_MAX=40           # лимит TSPU-блоков

ST=${VPN_SMART_STATE_DIR:-/run/amnezia-smart}
NFT_SET="dst_vpn"     # единый сет в table inet awg_split
HOPELESS_FILE=${VPN_SMART_HOPELESS:-/etc/amnezia/hopeless.txt}
EP_CACHE=${VPN_SMART_EP_CACHE:-/var/lib/amnezia/endpoint}
# Транспорт: awg (amneziawg/awg0) или vless (sing-box, проверки через socks).
TRANSPORT=$(cat "${VPN_SMART_TRANSPORT:-/var/lib/amnezia/premium/transport}" 2>/dev/null || echo awg)
VLESS_SOCKS=127.0.0.1:10809

# Политика при недоступном туннеле/шлюзе:
#   closed (по умолчанию) — TSPU-блоки НЕ снимаем, помеченный трафик
#                           удерживается (vpn-policy-ctl: drop в vpn_hold);
#   open                  — как раньше: снять блоки, пустить напрямую.
FAIL_POLICY=${VPN_SMART_FAIL_POLICY:-}
if [ -z "$FAIL_POLICY" ]; then
    FAIL_POLICY=$(python3 -c 'import json;d=json.load(open("/var/lib/amnezia/vpn/settings.json"));print(d.get("fail_policy","closed"))' 2>/dev/null || echo closed)
fi
case "$FAIL_POLICY" in open|closed) ;; *) FAIL_POLICY=closed ;; esac

# Кросс-транспортный fallback: если Amnezia не поднимается — уходим на VLESS
# (если сохранена xray-подписка), а пока активен VLESS — периодически проверяем
# текущий awg0.conf на временном интерфейсе и возвращаемся на Amnezia, когда
# она снова доступна.
FALLBACK_ENABLED=${VPN_SMART_FALLBACK:-1}
VLESS_URL_FILE=${VPN_SMART_VLESS_URL_FILE:-/var/lib/amnezia/vless/subscription.url}
VLESS_SWITCH=${VPN_SMART_VLESS_SWITCH:-/usr/local/sbin/vless-switch.sh}
VLESS_OFF=${VPN_SMART_VLESS_OFF:-/usr/local/sbin/vless-off.sh}
AWG_PROBE=${VPN_SMART_AWG_PROBE:-/usr/local/sbin/awg-probe.sh}
AWG_RETURN_INTERVAL=${VPN_SMART_AWG_RETURN_INTERVAL:-600}
FALLBACK_COOLDOWN=${VPN_SMART_FALLBACK_COOLDOWN:-120}

# CDN/сервисные домены, которые не отвечают на «голый» GET ни напрямую,
# ни через VPN. Проверять их бессмысленно — не пускаем в безнадёжные.
SKIP_SUFFIXES="googlevideo.com ggpht.com ytimg.com gstatic.com googleusercontent.com googleapis.com akamaized.net akamai.net akamaihd.net network-lc.ru yandex-net.ru"

mkdir -p "$ST/cand" "$ST/routed" "$ST/hopeless"
exec 9>"$ST.lock"
flock -n 9 || exit 0

now=$(date +%s)
health_fails=$(cat "$ST/health_fails" 2>/dev/null || echo 0)
rot_fails=$(cat "$ST/rot_fails" 2>/dev/null || echo 0)
GW_EXCLUDE=$(cat "$EP_CACHE" 2>/dev/null || true)

_unroute() {
    local dom="$1" rip
    for rip in $(cat "$ST/routed/$dom.ips" 2>/dev/null); do
        nft delete element inet awg_split $NFT_SET { $rip } 2>/dev/null
    done
    rm -f "$ST/routed/$dom" "$ST/routed/$dom.ips" "$ST/routed/$dom.chk" "$ST/routed/$dom.vchk"
}

_revert_all() {
    local f bip
    nft flush set inet awg_split $NFT_SET 2>/dev/null
    for f in "$ST"/routed/*; do
        case "$f" in *.ips|*.chk|*.vchk|*.bare) continue ;; esac
        [ -f "$f" ] && rm -f "$f" "$f.ips" "$f.chk" "$f.vchk"
    done
    for f in "$ST"/routed/*.bare; do
        [ -f "$f" ] || continue
        bip=${f##*/}; bip=${bip%.bare}
        nft delete element inet awg_split $NFT_SET { $bip } 2>/dev/null
        rm -f "$f" "$f.ips"
    done
}

is_ignored() {
    local d="$1" s
    for s in $SKIP_SUFFIXES; do
        case "$d" in "$s"|*."$s") return 0 ;; esac
    done
    return 1
}

# ================================================================
# 1. GW-канарейка
# ================================================================
gw_dead=0
if ! ping -c 2 -W $GW_TIMEOUT -I "$WAN_IF" "$WAN_GW" >/dev/null 2>&1; then
    gw_dead=1
    if [ -n "$(ls "$ST"/routed 2>/dev/null | grep -vcE '\.(ips|chk|vchk|bare)$')" ]; then
        if [ "$FAIL_POLICY" = open ]; then
            _revert_all
            logger -t smart-vpn "КАНАРЬКА: шлюз $WAN_GW недоступен — TSPU-блоки сняты (fail-open), cooldown 300с"
        else
            logger -t smart-vpn "КАНАРЬКА: шлюз $WAN_GW недоступен — fail-closed: TSPU-блоки удерживаются, cooldown 300с"
        fi
        echo $((now + 300)) > "$ST/cooldown_until"
    else
        logger -t smart-vpn "шлюз $WAN_GW недоступен — авария апстрима, VPN не используем"
    fi
fi

# ================================================================
# 2. Проверка туннеля (данные ходят?)
# ================================================================
# Проба выхода через текущий транспорт: awg0 или VLESS (socks sing-box).
tunnel_probe() {
    local url="$1" timeout="$2"
    if [ "$TRANSPORT" = vless ]; then
        curl -s -o /dev/null -m "$timeout" --socks5-hostname "$VLESS_SOCKS" "$url"
    else
        curl -s -o /dev/null -m "$timeout" --interface "$VPN_IF" "$url"
    fi
}

# Amnezia не поднимается — попробовать VLESS по сохранённой xray-подписке.
# Возвращает 0, если переключение удалось (тогда цикл надо завершить exit 0).
try_vless_fallback() {
    [ "$FALLBACK_ENABLED" = 1 ] || return 1
    [ -s "$VLESS_URL_FILE" ] || return 1
    [ -x "$VLESS_SWITCH" ] || return 1
    local last
    last=$(cat "$ST/vless_fallback_at" 2>/dev/null || echo 0)
    [ $(( now - last )) -lt "$FALLBACK_COOLDOWN" ] && return 1
    echo "$now" > "$ST/vless_fallback_at"
    logger -t smart-vpn "Amnezia не поднимается — переключаюсь на VLESS"
    if timeout 540 "$VLESS_SWITCH" sub "$VLESS_URL_FILE" >/dev/null 2>&1; then
        logger -t smart-vpn "fallback: транспорт переключён на VLESS"
        echo 0 > "$ST/health_fails" 2>/dev/null
        return 0
    fi
    logger -t smart-vpn "fallback на VLESS не удался"
    return 1
}

# VLESS не поднимается — проверить текущий awg0.conf на временном интерфейсе
# (awg-probe) и, если handshake есть, вернуться на Amnezia.
try_awg_fallback() {
    [ "$FALLBACK_ENABLED" = 1 ] || return 1
    [ -x "$AWG_PROBE" ] || return 1
    echo "$now" > "$ST/awg_probe_at" 2>/dev/null
    if timeout 40 "$AWG_PROBE" >/dev/null 2>&1; then
        logger -t smart-vpn "VLESS не поднимается, Amnezia доступна — возвращаю AWG"
        if timeout 90 "$VLESS_OFF" >/dev/null 2>&1; then
            echo 0 > "$ST/health_fails" 2>/dev/null
            return 0
        fi
    fi
    return 1
}

if [ "$gw_dead" = 0 ]; then
    if tunnel_probe "$HEALTH_URL" "$HEALTH_TIMEOUT"; then
        echo 0 > "$ST/health_fails" 2>/dev/null
        echo 0 > "$ST/rot_fails" 2>/dev/null
        [ "$TRANSPORT" = awg ] && [ -x /usr/local/sbin/awg-select.sh ] \
            && /usr/local/sbin/awg-select.sh ok 2>/dev/null
    else
        bf=$(( $(cat "$ST/health_fails" 2>/dev/null || echo 0) + 1 ))
        echo "$bf" > "$ST/health_fails"
        if [ "$bf" -ge "$HEALTH_FAIL_N" ]; then
            if [ "$FAIL_POLICY" = open ]; then
                _revert_all
            else
                logger -t smart-vpn "туннель down — fail-closed: TSPU-блоки удерживаются (без снятия)"
            fi
            [ "$TRANSPORT" = awg ] && [ -x /usr/local/sbin/awg-select.sh ] \
                && /usr/local/sbin/awg-select.sh fail 2>/dev/null
            echo 0 > "$ST/health_fails"
            echo $((now + 300)) > "$ST/cooldown_until"
            rf=$(cat "$ST/rot_fails" 2>/dev/null || echo 0)
            if [ "$TRANSPORT" = vless ]; then
                echo $((rf + 1)) > "$ST/rot_fails"
                systemctl restart vless-client 2>/dev/null
                logger -t smart-vpn "VLESS down — рестарт vless-client, cooldown 300с"
                # даём sing-box подняться; если не вышло — пробуем вернуться на AWG
                sleep 4
                if ! tunnel_probe "$HEALTH_URL" 8; then
                    try_awg_fallback && exit 0
                fi
            elif [ -x /usr/local/sbin/premium-failover.sh ]; then
                out=$(/usr/local/sbin/premium-failover.sh 2>&1)
                rc=$?
                if [ "$rc" -eq 0 ]; then
                    echo 0 > "$ST/rot_fails"
                    logger -t smart-vpn "туннель down повторно — failover: $(printf '%s' "$out" | tail -n 1)"
                else
                    echo $((rf + 1)) > "$ST/rot_fails"
                    logger -t smart-vpn "туннель down — failover не удался: $(printf '%s' "$out" | tail -n 1)"
                    try_vless_fallback && exit 0
                fi
            elif [ "$rf" -ge 1 ] && [ -x /usr/local/sbin/awg-select.sh ] \
               && ls /etc/amnezia/amneziawg/servers/*.conf >/dev/null 2>&1; then
                out=$(/usr/local/sbin/awg-select.sh next 2>&1)
                # быстрая проверка после переключения: до 2 доборов
                tries=0
                while [ "$tries" -lt 2 ]; do
                    sleep 4
                    curl -s -o /dev/null -m 6 --interface "$VPN_IF" "$HEALTH_URL" && break
                    /usr/local/sbin/awg-select.sh fail >/dev/null 2>&1
                    nxt=$(/usr/local/sbin/awg-select.sh next 2>&1)
                    [ "$nxt" = "$out" ] && break
                    out=$nxt
                    tries=$((tries + 1))
                done
                echo 0 > "$ST/rot_fails"
                logger -t smart-vpn "туннель down повторно — ротация VPN-сервера: $out (проверок: $((tries + 1)))"
            else
                echo $((rf + 1)) > "$ST/rot_fails"
                systemctl restart amneziawg 2>/dev/null
                logger -t smart-vpn "туннель down — откат TSPU-блоков + рестарт awg0, cooldown 300с"
                sleep 4
                if ! tunnel_probe "$HEALTH_URL" 8; then
                    try_vless_fallback && exit 0
                fi
            fi
        fi
    fi
fi

# ================================================================
# 2в. Возврат на Amnezia, когда она снова доступна
# ================================================================
# Пока активен VLESS, раз в AWG_RETURN_INTERVAL секунд проверяем текущий
# awg0.conf на временном интерфейсе (awg-probe, без переключения). Если
# handshake прошёл — возвращаемся на AmneziaWG.
if [ "$gw_dead" = 0 ] && [ "$TRANSPORT" = vless ] && [ "$FALLBACK_ENABLED" = 1 ] \
   && [ -x "$AWG_PROBE" ]; then
    last_probe=$(cat "$ST/awg_probe_at" 2>/dev/null || echo 0)
    if [ $(( now - last_probe )) -ge "$AWG_RETURN_INTERVAL" ]; then
        echo "$now" > "$ST/awg_probe_at"
        if timeout 40 "$AWG_PROBE" >/dev/null 2>&1; then
            logger -t smart-vpn "Amnezia снова доступна — возврат на AWG"
            if timeout 90 "$VLESS_OFF" >/dev/null 2>&1; then
                echo 0 > "$ST/health_fails" 2>/dev/null
                exit 0
            fi
        fi
    fi
fi

# ================================================================
# 2б. Восстановление dst_vpn после reload nftables
# ================================================================
# `awg-split-reload.sh` (и `reload-nftables.sh`) пересоздают таблицу из
# шаблона, где dst_vpn пуст, а state-файлы TSPU-блоков остаются на диске.
# Без досыпки такие домены уходят напрямую до истечения TTL: блок 3 их
# пропускает, потому что «уже маршрутизированы». Досыпаем идемпотентно.
NFT_READY=0
if nft list table inet awg_split >/dev/null 2>&1; then
    NFT_READY=1
    resynced=0
    for f in "$ST"/routed/*.ips; do
        [ -f "$f" ] || continue
        while read -r rip; do
            [ -n "$rip" ] || continue
            nft get element inet awg_split "$NFT_SET" \{ "$rip" \} >/dev/null 2>&1 && continue
            if nft add element inet awg_split "$NFT_SET" \{ "$rip" \} 2>/dev/null; then
                resynced=$((resynced + 1))
            fi
        done < "$f"
    done
    if [ "$resynced" -gt 0 ]; then
        logger -t smart-vpn "dst_vpn: восстановлено $resynced адресов после reload nftables"
    fi
else
    logger -t smart-vpn "таблица inet awg_split недоступна — детектор пропускает цикл"
fi

# ================================================================
# 3. TSPU-детектор: безответные коннекты → кандидаты
# ================================================================
cooldown_until=$(cat "$ST/cooldown_until" 2>/dev/null || echo 0)

if [ "$gw_dead" = 0 ] && [ "$NFT_READY" = 1 ]; then
    # 3а. срез безответных
    sample=$( {
        conntrack -L -p tcp 2>/dev/null | grep "SYN_SENT" \
          | awk 'match($0,/dst=[0-9.]+/){ip=substr($0,RSTART+4,RLENGTH-4)}
                 match($0,/dport=[0-9]+/){port=substr($0,RSTART+6,RLENGTH-6)}
                 (port==80||port==443){print ip}' ;
        conntrack -L -p udp 2>/dev/null | grep "UNREPLIED" \
          | awk 'match($0,/dst=[0-9.]+/){ip=substr($0,RSTART+4,RLENGTH-4)}
                 match($0,/dport=[0-9]+/){port=substr($0,RSTART+6,RLENGTH-6)}
                 port==443{print ip}' ;
    } | sort -u )

    # 3б. агрегация по циклам
    declare -A CNT
    for f in "$ST"/cand/*; do
        [ -f "$f" ] || continue
        CNT[${f##*/}]=$(cat "$f" 2>/dev/null || echo 0)
    done
    for ip in "${!CNT[@]}"; do
        if ! printf "%s\n" $sample | grep -qx "$ip"; then
            rm -f "$ST/cand/$ip"; unset "CNT[$ip]"
        fi
    done
    for ip in $sample; do
        case "$ip" in
            10.*|127.*|169.254.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|\
            100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*|\
            2[23][0-9].*|2[4-9][0-9].*|22[4-9].*|*:*) continue ;;
        esac
        [ "$ip" = "$GW_EXCLUDE" ] && continue
        c=${CNT[$ip]:-0}
        CNT[$ip]=$((c+1))
        echo ${CNT[$ip]} > "$ST/cand/$ip"
    done

    # 3в. карта доменов из журнала dnsmasq
    journalctl -u dnsmasq --since "-15 min" --no-pager 2>/dev/null \
      | awk '$(NF-1)=="is" && $NF ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ {print $(NF-2), $NF}' \
      > "$ST/dnsmap"

    domain_for() { grep " $1\$" "$ST/dnsmap" 2>/dev/null | tail -n 1 | awk '{print $1}'; }

    is_hopeless() {
        local d="$1" f lf
        [ -r "$HOPELESS_FILE" ] && grep -qx -- "$d" "$HOPELESS_FILE" 2>/dev/null && return 0
        f="$ST/hopeless/$d"; lf=$(cat "$f" 2>/dev/null || echo 0)
        if [ "$lf" -gt "$now" ]; then return 0; fi
        rm -f "$f"
        return 1
    }

    in_set() { nft list set inet awg_split "$1" 2>/dev/null | grep -q "$2"; }

    probe_dom() {
        curl -s -o /dev/null -m 8 --interface "$WAN_IF" "https://$1/" \
     || curl -s -o /dev/null -m 8 --interface "$WAN_IF" "https://$1/"
    }
    probe_vpn() {
        if [ "$TRANSPORT" = vless ]; then
            curl -s -o /dev/null -m 8 --socks5-hostname "$VLESS_SOCKS" "https://$1/" \
         || curl -s -o /dev/null -m 8 --socks5-hostname "$VLESS_SOCKS" "https://$1/"
        else
            curl -s -o /dev/null -m 8 --interface "$VPN_IF" "https://$1/" \
         || curl -s -o /dev/null -m 8 --interface "$VPN_IF" "https://$1/"
        fi
    }

    # 3г. маршрутизация кандидатов
    pend=""
    for ip in "${!CNT[@]}"; do
        [ "${CNT[$ip]}" -ge "$TSPU_FAIL_N" ] || continue
        in_set $NFT_SET "$ip" && continue
        dom=$(domain_for "$ip")

        if [ -n "$dom" ]; then
            # CDN/сервисные домены: голый GET бессмыслен — тихо пропускаем
            if is_ignored "$dom"; then
                rm -f "$ST/cand/$ip"
                continue
            fi
            is_hopeless "$dom" && continue
            [ -f "$ST/routed/$dom" ] && continue
            : > "$ST/routed/$dom"
            pend="$pend $dom"
        else
            [ "${CNT[$ip]}" -ge "$BARE_FAIL_N" ] || continue
            [ -f "$ST/routed/$ip.bare" ] && continue
            echo "$now" > "$ST/routed/$ip.bare"
            echo "$ip" > "$ST/routed/$ip.bare.ips"
            nft add element inet awg_split $NFT_SET { $ip } 2>/dev/null
            logger -t smart-vpn "TSPU: $ip — коннекты без ответа ${CNT[$ip]}x, pure IP → VPN (TTL ${BARE_TTL}с)"
        fi
    done

    pend=$(printf "%s\n" $pend | sed "/^$/d" | sort -u)
    if [ -n "$pend" ]; then
        for dom in $pend; do
            ( probe_dom "$dom" >/dev/null 2>&1 && echo ok || echo fail ) > "$ST/routed/$dom.chk" &
            ( probe_vpn "$dom" >/dev/null 2>&1 && echo ok || echo fail ) > "$ST/routed/$dom.vchk" &
        done
        wait
        for dom in $pend; do
            dchk=$(cat "$ST/routed/$dom.chk" 2>/dev/null)
            vchk=$(cat "$ST/routed/$dom.vchk" 2>/dev/null)
            if [ "$dchk" = ok ]; then
                rm -f "$ST/routed/$dom" "$ST/routed/$dom.chk" "$ST/routed/$dom.vchk"
            elif [ "$vchk" = ok ]; then
                echo "$now 0 0" > "$ST/routed/$dom"
                ips=$(for a in 1 2; do dig +short +time=3 +tries=1 @127.0.0.1 "$dom" A 2>/dev/null \
                       | grep -E "^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$"; done | sort -u)
                printf "%s\n" "$ips" > "$ST/routed/$dom.ips"
                for rip in $ips; do
                    nft add element inet awg_split $NFT_SET { $rip } 2>/dev/null
                done
                logger -t smart-vpn "TSPU: $dom напрямую не отвечает, через VPN доступен → в dst_vpn"
            else
                rm -f "$ST/routed/$dom" "$ST/routed/$dom.chk" "$ST/routed/$dom.vchk"
                if is_ignored "$dom"; then
                    continue
                fi
                echo $((now + HOPELESS_TTL)) > "$ST/hopeless/$dom"
                logger -t smart-vpn "безнадёжные: $dom (down оба пути) — не проверяем ${HOPELESS_TTL}с"
            fi
        done
    fi

    # ================================================================
    # 4. Возврат TSPU-блоков на прямой канал
    # ================================================================
    routed_list=$(ls "$ST/routed" 2>/dev/null | grep -vE "\.(ips|chk|vchk|bare)$" || true)
    if [ -n "$routed_list" ]; then
        for dom in $routed_list; do
            ( probe_dom "$dom" >/dev/null 2>&1 && echo ok || echo fail ) > "$ST/routed/$dom.chk"  &
            ( probe_vpn "$dom" >/dev/null 2>&1 && echo ok || echo fail ) > "$ST/routed/$dom.vchk" &
        done
        wait
        tunnel_ok=0
        tunnel_probe "$HEALTH_URL" 8 && tunnel_ok=1
        for dom in $routed_list; do
            read -r lf oks vf < "$ST/routed/$dom" 2>/dev/null || { rm -f "$ST/routed/$dom"; continue; }
            oks=${oks:-0}; vf=${vf:-0}
            if [ "$(cat "$ST/routed/$dom.chk" 2>/dev/null)" = ok ]; then
                oks=$((oks+1)); lf=$now
            else
                oks=0
            fi
            if [ "$tunnel_ok" = 1 ] && [ "$(cat "$ST/routed/$dom.vchk" 2>/dev/null)" = fail ]; then
                vf=$((vf+1))
            else
                vf=0
            fi

            if [ "$vf" -ge "$HOPELESS_VPNN" ]; then
                _unroute "$dom"
                if ! is_ignored "$dom"; then
                    echo $((now + HOPELESS_TTL)) > "$ST/hopeless/$dom"
                    logger -t smart-vpn "безнадёжные: $dom (перестал работать и через VPN ${HOPELESS_VPNN}x)"
                fi
            elif [ "$oks" -ge "$TSPU_OK_N" ]; then
                _unroute "$dom"
                logger -t smart-vpn "TSPU: $dom напрямую работает (${TSPU_OK_N}x) — возврат"
            elif [ $((now - lf)) -gt "$TSPU_TTL" ]; then
                _unroute "$dom"
                logger -t smart-vpn "TSPU: $dom снимается по TTL (${TSPU_TTL}с)"
            else
                echo "$lf $oks $vf" > "$ST/routed/$dom"
            fi
        done
    fi
fi

# ================================================================
# 5. TTL: pure IP и безнадёжные
# ================================================================
for f in "$ST"/routed/*.bare; do
    [ -f "$f" ] || continue
    lf=$(cat "$f" 2>/dev/null || echo 0)
    if [ $((now - lf)) -gt "$BARE_TTL" ]; then
        bip=${f##*/}; bip=${bip%.bare}
        nft delete element inet awg_split $NFT_SET { $bip } 2>/dev/null
        rm -f "$f" "$f.ips"
        logger -t smart-vpn "TSPU: $bip снимается по TTL (pure IP)"
    fi
done

for f in "$ST"/hopeless/*; do
    [ -f "$f" ] || continue
    lf=$(cat "$f" 2>/dev/null || echo 0)
    if [ "$lf" -lt "$now" ]; then
        rm -f "$f"
    fi
done

# ================================================================
# 6. nozapret: endpoint всегда в исключениях дурения
# ================================================================
EP=$(cat "$EP_CACHE" 2>/dev/null)
if [ -n "$EP" ] && nft list table inet zapret2 >/dev/null 2>&1; then
    nft list set inet zapret2 nozapret 2>/dev/null | grep -q "$EP" || \
        nft add element inet zapret2 nozapret { $EP } 2>/dev/null
fi

# --- лимит записей ---
n=$(ls "$ST/routed" 2>/dev/null | grep -vcE "\.(ips|chk|vchk|bare)$" || true)
nb=$(ls "$ST"/routed/*.bare 2>/dev/null | wc -l)
if [ $(( ${n:-0} + ${nb:-0} )) -gt "$TSPU_MAX" ]; then
    oldest=$(for f in "$ST"/routed/*; do
                 case "$f" in *.ips|*.chk|*.vchk) continue ;; esac
                 lf=$(head -n1 "$f" 2>/dev/null | awk '{print $1}')
                 [ -n "$lf" ] && echo "$lf $f"
             done | sort -n | head -n 1 | awk '{print $2}')
    if [ -n "$oldest" ]; then
        dom=${oldest##*/}
        for rip in $(cat "$oldest.ips" 2>/dev/null); do
            nft delete element inet awg_split $NFT_SET { $rip } 2>/dev/null
        done
        rm -f "$oldest" "$oldest.ips" "$oldest.chk" "$oldest.vchk"
        logger -t smart-vpn "TSPU: переполнение (>$TSPU_MAX), снят $dom"
    fi
fi

# --- политика удержания (fail-closed) ---
if [ -x /usr/local/sbin/vpn-policy-ctl.sh ]; then
    /usr/local/sbin/vpn-policy-ctl.sh apply >/dev/null 2>&1 || true
fi

exit 0
