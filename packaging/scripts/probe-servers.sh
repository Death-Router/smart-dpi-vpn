#!/bin/bash
# probe-servers: ночное окно обслуживания Smart VPN.
#
# Проверяет серверы пула и отключённые серверы:
#   1) доступность — handshake + реальный HTTPS через туннель;
#   2) отзывчивость — ping через туннель (TCP RTT, иначе ICMP);
#   3) скорость — скачивание 10 МБ и отдача 2 МБ через туннель, Мбит/с.
# Результаты пишутся в /var/lib/amnezia/metrics/<cc>, показываются в панели
# и командой `awg-select.sh quality`.
#
#   sudo probe-servers.sh --dry-run      # только план, ничего не трогает
#   sudo probe-servers.sh                # пул + отключённые
#   sudo probe-servers.sh --quality-only # только замеры пула, без disabled
#   sudo probe-servers.sh --no-speed     # без скачивания (быстро)
#   sudo probe-servers.sh fi no          # только указанные
#   sudo probe-servers.sh --timeout 40   # ждать handshake дольше (25 с)
#
# Внимание: туннель кратковременно перезапускается на каждом сервере —
# VPN-трафик (Telegram и TSPU-блоки) прерывается на время проверки.
set -u

TIMEOUT=25
DRY=0
NO_SPEED=0
QUALITY_ONLY=0
LIST=""
SPEED_BYTES=${SPEED_BYTES:-10000000}
SPEED_URL=${SPEED_URL:-"https://speed.cloudflare.com/__down?bytes=$SPEED_BYTES"}
SPEED_FALLBACK=${SPEED_FALLBACK:-"https://proof.ovh.net/files/10Mb.dat"}
UPLOAD_URL=${UPLOAD_URL:-"https://speed.cloudflare.com/__up"}
UPLOAD_BYTES=${UPLOAD_BYTES:-2000000}
UPLOAD_FILE=${UPLOAD_FILE:-/run/probe-servers.up}
PING_URL=${PING_URL:-"https://speed.cloudflare.com/__down?bytes=1"}

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --timeout) TIMEOUT="$2"; shift ;;
        --no-speed) NO_SPEED=1 ;;
        --quality-only) QUALITY_ONLY=1 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) LIST="$LIST $1" ;;
    esac
    shift
done

[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }
command -v awg >/dev/null || { echo "нет awg"; exit 1; }
SELECT=/usr/local/sbin/awg-select.sh
LOCK=/run/amnezia-smart.lock
STATE=${AWG_STATE:-/var/lib/amnezia}
METRICS=${AWG_METRICS:-$STATE/metrics}
SRV=/etc/amnezia/amneziawg/servers
DIS=/etc/amnezia/amneziawg/servers-disabled
[ -x "$SELECT" ] || { echo "нет $SELECT"; exit 1; }

mkdir -p /run/amnezia-smart "$METRICS"
exec 9>"$LOCK"
flock -w 120 9 || { echo "не дождался блокировки (идёт цикл детектора)"; exit 1; }

if [ "$NO_SPEED" = 0 ] && [ "$DRY" = 0 ]; then
    dd if=/dev/zero of="$UPLOAD_FILE" bs="$UPLOAD_BYTES" count=1 status=none 2>/dev/null || true
    trap 'rm -f "$UPLOAD_FILE"' EXIT
fi

original=$($SELECT status)
[ -n "$original" ] || { echo "нет активного сервера"; exit 1; }

endpoint_of() {
    local cc=$1 f
    for f in "$SRV/$cc.conf" "$DIS/$cc.conf"; do
        [ -f "$f" ] || continue
        grep -m1 "^Endpoint" "$f" 2>/dev/null | awk '{print $3}'
        return 0
    done
}

health() { # handshake + реальные данные через туннель
    local hs age
    hs=$(awg show awg0 latest-handshakes 2>/dev/null | awk '{print $2}' | head -n1)
    [ -n "${hs:-}" ] || return 1
    age=$(( $(date +%s) - hs ))
    [ "$age" -lt 120 ] || return 1
    curl -s -o /dev/null -m 10 --interface awg0 https://www.telegram.org/
}

wait_health() {
    local t=0
    while [ "$t" -lt "$TIMEOUT" ]; do
        health && return 0
        sleep 2; t=$((t + 2))
    done
    return 1
}

save_metrics() { # cc alive ping jitter loss down bytes up upbytes method
    local cc=$1 alive=$2 ping=${3:-} jitter=${4:-} loss=${5:-}
    local down=${6:-} bytes=${7:-} up=${8:-} upbytes=${9:-} method=${10:-}
    local tmp="$METRICS/.$cc.tmp"
    {
        echo "checked_at=$(date +%s)"
        echo "alive=$alive"
        echo "ping_ms=$ping"
        echo "jitter_ms=$jitter"
        echo "loss_pct=$loss"
        echo "down_mbps=$down"
        echo "bytes=$bytes"
        echo "up_mbps=$up"
        echo "up_bytes=$upbytes"
        echo "method=$method"
        echo "endpoint=$(endpoint_of "$cc")"
    } > "$tmp" && mv -f "$tmp" "$METRICS/$cc"
}

ping_icmp() { # → "avg jitter loss icmp"; ICMP часто заблокирован на VPS
    command -v ping >/dev/null 2>&1 || return 1
    local out loss avg jitter
    out=$(ping -I awg0 -c 5 -W 2 -q 1.1.1.1 2>/dev/null) || true
    loss=$(printf '%s\n' "$out" | sed -n 's/.* \([0-9][0-9]*\)% packet loss.*/\1/p' | head -n1)
    [ -n "${loss:-}" ] || return 1
    [ "$loss" -lt 100 ] || return 1
    read -r avg jitter < <(printf '%s\n' "$out" | \
        sed -n 's/.*= \([0-9.]*\)\/\([0-9.]*\)\/\([0-9.]*\)\/\([0-9.]*\) ms/\2 \4/p')
    [ -n "${avg:-}" ] || return 1
    echo "$avg ${jitter:-0} $loss icmp"
}

ping_tcp() { # → "avg jitter loss tcp"; RTT TCP-рукопожатия через туннель
    local i=0 n=5 ok=0 sum=0 min="" max="" loss avg jitter
    local out nl tc code val
    while [ "$i" -lt "$n" ]; do
        out=$(curl -s -o /dev/null -m 6 --interface awg0 \
            -w '%{time_namelookup} %{time_connect} %{http_code}' "$PING_URL" 2>/dev/null) || true
        nl=""; tc=""; code=""
        read -r nl tc code <<< "$out" || true
        if [ "${code:-000}" != "000" ] && [ -n "${tc:-}" ]; then
            val=$(awk -v a="${nl:-0}" -v b="$tc" 'BEGIN{printf "%.1f", (b-a)*1000}')
            sum=$(awk -v s="$sum" -v v="$val" 'BEGIN{printf "%.1f", s+v}')
            ok=$((ok + 1))
            if [ -z "$min" ] || awk -v v="$val" -v m="$min" 'BEGIN{exit !(v<m)}'; then min=$val; fi
            if [ -z "$max" ] || awk -v v="$val" -v m="$max" 'BEGIN{exit !(v>m)}'; then max=$val; fi
        fi
        i=$((i + 1))
    done
    [ "$ok" -gt 0 ] || return 1
    avg=$(awk -v s="$sum" -v n="$ok" 'BEGIN{printf "%.1f", s/n}')
    jitter=$(awk -v a="$min" -v b="$max" 'BEGIN{printf "%.1f", b-a}')
    loss=$(( (n - ok) * 100 / n ))
    echo "$avg $jitter $loss tcp"
}

speed_test() { # → "mbps bytes"; Cloudflare, затем OVH
    local url out bps bytes sec code mbps
    for url in "$SPEED_URL" "$SPEED_FALLBACK"; do
        [ -n "$url" ] || continue
        out=$(curl -s -o /dev/null -m 25 --interface awg0 \
            -w '%{speed_download} %{size_download} %{time_total} %{http_code}' "$url" 2>/dev/null) || true
        bps=""; bytes=""; sec=""; code=""
        read -r bps bytes sec code <<< "$out" || true
        if [ "${code:-000}" = "200" ] && [ "${bytes:-0}" -gt 100000 ] && [ "${bps:-0}" -gt 0 ]; then
            mbps=$(awk -v b="$bps" 'BEGIN{printf "%.1f", b*8/1000000}')
            echo "$mbps $bytes"
            return 0
        fi
    done
    return 1
}

upload_test() { # → "mbps bytes"; 2 МБ POST через туннель
    [ -s "$UPLOAD_FILE" ] || return 1
    local out up bytes sec code mbps
    out=$(curl -s -o /dev/null -m 25 --interface awg0 \
        --data-binary @"$UPLOAD_FILE" \
        -w '%{speed_upload} %{size_upload} %{time_total} %{http_code}' "$UPLOAD_URL" 2>/dev/null) || true
    up=""; bytes=""; sec=""; code=""
    read -r up bytes sec code <<< "$out" || true
    if [ "${code:-000}" = "200" ] && [ "${bytes:-0}" -gt 100000 ] && [ "${up:-0}" -gt 0 ]; then
        mbps=$(awk -v b="$up" 'BEGIN{printf "%.1f", b*8/1000000}')
        echo "$mbps $bytes"
        return 0
    fi
    return 1
}

measure() { # cc
    local cc=$1 p="" j="" l="" m="" down="" bytes="" up="" upb=""
    # TCP RTT ближе к реальному HTTP; ICMP на VPS часто rate-limited/заблокирован.
    if read -r p j l m < <(ping_tcp); then
        :
    elif read -r p j l m < <(ping_icmp); then
        :
    else
        m="none"
    fi
    if [ "$NO_SPEED" = 0 ]; then
        read -r down bytes < <(speed_test) || { down=""; bytes=""; }
        read -r up upb < <(upload_test) || { up=""; upb=""; }
    fi
    save_metrics "$cc" 1 "$p" "$j" "$l" "$down" "$bytes" "$up" "$upb" "${m:-none}"
    printf "   %-4s ping=%s мс · jitter=%s · loss=%s%% · ↓%s / ↑%s Мбит/с\n" \
        "$cc" "${p:--}" "${j:--}" "${l:--}" "${down:--}" "${up:--}"
}

restore() {
    echo "→ возврат на $original"
    if [ "$($SELECT status 2>/dev/null)" != "$original" ]; then
        $SELECT "$original" >/dev/null 2>&1 || true
    fi
    if wait_health; then
        echo "   активен $original, туннель жив"
        return 0
    fi
    echo "   ВНИМАНИЕ: $original не поднялся, пробую другие серверы пула"
    $SELECT next >/dev/null 2>&1 || true
    if wait_health; then
        echo "   активен $($SELECT status)"
    else
        echo "   ВНИМАНИЕ: пул не дал рабочего сервера"
    fi
}

# Какие серверы проверяем: активный, пул, отключённые (или только указанные).
pool=$($SELECT list | xargs)
disabled=""
if [ -z "$LIST" ] && [ "$QUALITY_ONLY" = 0 ]; then
    disabled=$($SELECT disabled | tail -n +2 | awk '{print $1}' | xargs)
fi
if [ -n "$LIST" ]; then
    targets=$(printf '%s\n' $LIST | awk 'NF && !seen[$0]++' | xargs)
else
    targets=$(printf '%s\n' "$original $pool $disabled" | tr ' ' '\n' | \
        awk 'NF && !seen[$0]++' | xargs)
fi
[ -n "$targets" ] || { echo "нечего проверять"; exit 0; }

echo "активный сервер: $original"
echo "проверяем: $targets (таймаут ${TIMEOUT}с на сервер)"
[ "$DRY" = 1 ] && echo "(dry-run: только план)"
[ "$NO_SPEED" = 1 ] && echo "(скорость не замеряется: --no-speed)"

alive=0; dead=0; skipped=0
for cc in $targets; do
    was_disabled=0
    [ -f "$DIS/$cc.conf" ] && was_disabled=1
    if [ ! -f "$SRV/$cc.conf" ] && [ "$was_disabled" = 0 ]; then
        echo "- $cc: нет ни в пуле, ни в disabled — пропуск"
        skipped=$((skipped + 1)); continue
    fi
    if [ "$DRY" = 1 ]; then
        if [ "$was_disabled" = 1 ]; then
            echo "- $cc: включить, переключиться, замерить ping/скорость; при отказе — обратно в disabled"
        else
            echo "- $cc: переключиться, замерить ping/скорость"
        fi
        continue
    fi

    echo "- $cc: $([ "$was_disabled" = 1 ] && echo 'включаю и ' )переключаюсь…"
    if [ "$was_disabled" = 1 ]; then
        $SELECT enable "$cc" >/dev/null 2>&1 || true
    fi
    if [ "$($SELECT status 2>/dev/null)" != "$cc" ]; then
        $SELECT "$cc" >/dev/null 2>&1 || true
    fi

    if wait_health; then
        echo "   $cc: ОЖИЛ (handshake + выход через туннель)"
        $SELECT ok "$cc" >/dev/null 2>&1 || true
        measure "$cc"
        alive=$((alive + 1))
    else
        echo "   $cc: не отвечает"
        save_metrics "$cc" 0
        $SELECT fail "$cc" >/dev/null 2>&1 || true
        dead=$((dead + 1))
        if [ "$was_disabled" = 1 ]; then
            # активный сервер нельзя disable — сначала вернуть рабочий
            $SELECT "$original" >/dev/null 2>&1 || true
            wait_health || true
            if [ "$($SELECT status 2>/dev/null)" = "$cc" ]; then
                $SELECT next >/dev/null 2>&1 || true
            fi
            $SELECT disable "$cc" >/dev/null 2>&1 || \
                echo "   ВНИМАНИЕ: не удалось вернуть $cc в servers-disabled"
        fi
    fi
done

if [ "$DRY" = 0 ]; then
    restore
    echo
    echo "итог: живых=$alive, без ответа=$dead, пропущено=$skipped"
    echo "замеры:"
    $SELECT quality 2>/dev/null || true
fi
