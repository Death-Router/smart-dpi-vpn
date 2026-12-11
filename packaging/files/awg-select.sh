#!/bin/bash
# awg-select: пул VPN-серверов Amnezia Premium (страны).
#
#   awg-select.sh list        — коды серверов в пуле
#   awg-select.sh status      — активная страна (код)
#   awg-select.sh pool        — таблица: ok/fail/состояние
#   awg-select.sh quality     — последние замеры: ping/джиттер/потери/скорость
#   awg-select.sh disabled    — отключённые серверы (servers-disabled)
#   awg-select.sh enable <cc> — вернуть сервер в пул
#   awg-select.sh disable <cc>— убрать сервер из пула (кроме активного)
#   awg-select.sh <cc>        — переключиться на страну
#   awg-select.sh next        — следующая ЖИВАЯ по кругу (с памятью о недоступных)
#   awg-select.sh ok [cc]     — отметить сервер живым (по умолчанию активный)
#   awg-select.sh fail [cc]   — отметить сервер недоступным (down, по умолчанию активный)
#
# Память: /var/lib/amnezia/{ok,fail,failcount}-<cc>.
# Сервер считается «плохим», если падал >= 2 раз и последний сбой был
# меньше BAD_TTL секунд назад (по умолчанию 1 час). При ротации плохие
# пропускаются; если плохие все — берётся самый давно падавший.
set -u
SRV=${AWG_SRV:-/etc/amnezia/amneziawg/servers}
DIS=${AWG_DIS:-/etc/amnezia/amneziawg/servers-disabled}
CONF=/etc/amnezia/amneziawg/awg0.conf
STATE=${AWG_STATE:-/var/lib/amnezia}
METRICS=${AWG_METRICS:-$STATE/metrics}
ACTIVE=$STATE/active_server
BAD_TTL=${BAD_TTL:-3600}
ND=$(date +%s)
mkdir -p "$STATE"

list_cc() { ls "$SRV"/*.conf 2>/dev/null | xargs -r -n1 basename | sed "s/\.conf$//"; }
list_dis() { ls "$DIS"/*.conf 2>/dev/null | xargs -r -n1 basename | sed "s/\.conf$//"; }
endpoint_of() { grep -m1 "^Endpoint" "$1" 2>/dev/null | awk "{print \$3}"; }
cur() { cat "$ACTIVE" 2>/dev/null || echo ""; }

mark_ok() {
    local cc=$1
    [ -n "$cc" ] || return 0
    echo "$ND" > "$STATE/ok-$cc"
    rm -f "$STATE/fail-$cc" "$STATE/failcount-$cc"
}
mark_fail() {
    local cc=$1 n
    [ -n "$cc" ] || return 0
    n=$(cat "$STATE/failcount-$cc" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$STATE/failcount-$cc"
    echo "$ND" > "$STATE/fail-$cc"
}
age() { # $1=файл -> секунды назад или пусто
    local t
    t=$(cat "$1" 2>/dev/null) || return 0
    [ -n "$t" ] && echo $((ND - t))
}
age_h() { # $1=epoch -> "5м"/"2ч"/"—"
    local t=$1 d
    [ -n "${t:-}" ] || { echo "—"; return 0; }
    d=$((ND - t)); [ "$d" -lt 0 ] && d=0
    if [ "$d" -lt 60 ]; then echo "${d}с"
    elif [ "$d" -lt 3600 ]; then echo "$((d / 60))м"
    elif [ "$d" -lt 86400 ]; then echo "$((d / 3600))ч"
    else echo "$((d / 86400))д"; fi
}
metric() { # $1=cc $2=ключ
    sed -n "s/^$2=//p" "$METRICS/$1" 2>/dev/null | head -n1
}
round1() { awk -v v="$1" 'BEGIN{printf "%.1f", v}' 2>/dev/null || echo "$1"; }
is_bad() {
    local cc=$1 t n
    t=$(cat "$STATE/fail-$cc" 2>/dev/null || echo "")
    [ -n "$t" ] || return 1
    n=$(cat "$STATE/failcount-$cc" 2>/dev/null || echo 0)
    [ "$n" -ge 2 ] || return 1
    [ $((ND - t)) -lt "$BAD_TTL" ] && return 0
    return 1
}

case "${1:-}" in
list)
    list_cc; exit 0 ;;
status)
    cur; exit 0 ;;
pool)
    current=$(cur)
    printf "%-8s %-10s %-12s %-12s %s\n" "сервер" "активен" "ok" "fail" "состояние"
    for cc in $(list_cc); do
        ok=$(age "$STATE/ok-$cc"); fl=$(age "$STATE/fail-$cc")
        state="ok"
        is_bad "$cc" && state="плохой"
        [ "$cc" = "$current" ] && state="активен"
        printf "%-8s %-10s %-12s %-12s %s\n" \
            "$cc" \
            "$([ "$cc" = "$current" ] && echo да || echo -)" \
            "$([ -n "$ok" ] && echo "${ok}с" || echo -)" \
            "$([ -n "$fl" ] && echo "${fl}с" || echo -)" \
            "$state"
    done
    exit 0 ;;
quality)
    if [ ! -d "$METRICS" ] || [ -z "$(ls -A "$METRICS" 2>/dev/null)" ]; then
        echo "замеров пока нет — запустите: probe-servers.sh --quality-only"
        exit 0
    fi
    printf "%-8s %-8s %-8s %-6s %-12s %-12s %s\n" \
        "сервер" "ping" "джиттер" "потери" "↓" "↑" "проверено"
    for cc in $(list_cc); do
        [ -f "$METRICS/$cc" ] || continue
        alive=$(metric "$cc" alive)
        ping=$(metric "$cc" ping_ms)
        jit=$(metric "$cc" jitter_ms)
        loss=$(metric "$cc" loss_pct)
        down=$(metric "$cc" down_mbps)
        up=$(metric "$cc" up_mbps)
        ts=$(metric "$cc" checked_at)
        if [ "${alive:-1}" = 0 ]; then
            printf "%-8s %-8s %-8s %-6s %-12s %-12s %s\n" \
                "$cc" "—" "—" "—" "нет ответа" "—" "$(age_h "$ts")"
            continue
        fi
        [ -n "$ping" ] && ping=$(round1 "$ping")
        [ -n "$jit" ] && jit=$(round1 "$jit")
        [ -n "$down" ] && down=$(round1 "$down")
        [ -n "$up" ] && up=$(round1 "$up")
        printf "%-8s %-8s %-8s %-6s %-12s %-12s %s\n" \
            "$cc" \
            "$([ -n "$ping" ] && echo "${ping}мс" || echo "—")" \
            "$([ -n "$jit" ] && echo "${jit}мс" || echo "—")" \
            "$([ -n "$loss" ] && echo "${loss}%" || echo "—")" \
            "$([ -n "$down" ] && echo "${down}Мбит/с" || echo "—")" \
            "$([ -n "$up" ] && echo "${up}Мбит/с" || echo "—")" \
            "$(age_h "$ts")"
    done
    exit 0 ;;
ok)
    mark_ok "${2:-$(cur)}"; exit 0 ;;
disabled)
    if [ -z "$(list_dis)" ]; then echo "(нет отключённых)"; exit 0; fi
    printf "%-8s %s\n" "сервер" "endpoint"
    for cc in $(list_dis); do
        printf "%-8s %s\n" "$cc" "$(endpoint_of "$DIS/$cc.conf")"
    done
    exit 0 ;;
enable)
    cc="${2:-}"
    [ -n "$cc" ] || { echo "укажите страну"; exit 1; }
    [ -f "$DIS/$cc.conf" ] || { echo "нет $DIS/$cc.conf"; exit 1; }
    install -m 0600 "$DIS/$cc.conf" "$SRV/$cc.conf"
    rm -f "$DIS/$cc.conf" "$STATE/fail-$cc" "$STATE/failcount-$cc"
    echo "$cc возвращён в пул"
    exit 0 ;;
disable)
    cc="${2:-}"
    [ -n "$cc" ] || { echo "укажите страну"; exit 1; }
    [ "$cc" = "$(cur)" ] && { echo "нельзя отключить активный сервер"; exit 1; }
    [ -f "$SRV/$cc.conf" ] || { echo "нет $SRV/$cc.conf"; exit 1; }
    mkdir -p "$DIS"
    mv "$SRV/$cc.conf" "$DIS/$cc.conf"
    rm -f "$STATE/fail-$cc" "$STATE/failcount-$cc" "$STATE/ok-$cc"
    echo "$cc убран из пула (в servers-disabled)"
    exit 0 ;;
fail)
    mark_fail "${2:-$(cur)}"; exit 0 ;;
esac

mapfile -t servers < <(list_cc)
[ ${#servers[@]} -gt 0 ] || { echo "пул пуст: $SRV"; exit 1; }
current=$(cur)

case "${1:-}" in
next)
    n=${#servers[@]}
    idx=-1
    for i in "${!servers[@]}"; do [ "${servers[$i]}" = "$current" ] && idx=$i; done

    # кандидаты по кругу, начиная со следующего
    chosen=""; fallback=""; fallback_t=0
    for k in $(seq 1 "$n"); do
        i=$(( (idx + k) % n ))
        cc=${servers[$i]}
        [ "$cc" = "$current" ] && continue
        if ! is_bad "$cc"; then chosen=$cc; break; fi
        t=$(cat "$STATE/fail-$cc" 2>/dev/null || echo 0)
        if [ -z "$fallback" ] || [ "$t" -lt "$fallback_t" ]; then
            fallback=$cc; fallback_t=$t
        fi
    done
    if [ -z "$chosen" ]; then
        chosen=${fallback:-${servers[0]}}
        [ "$chosen" = "$current" ] && chosen=${servers[0]}
    fi
    cc=$chosen
    ;;
*)
    # Защита от «молчаливого» fallback: если в этой копии нет ветки для
    # известной команды (старый скрипт), не трактуем её как имя страны.
    case "${1:-}" in
        quality|list|status|pool|disabled|ok|fail|next|enable|disable)
            echo "команда '$1' не поддерживается этой версией awg-select.sh" >&2
            exit 2 ;;
    esac
    cc="${1:-}"
    [ -n "$cc" ] || { echo "укажите страну"; exit 1; }
    [ -f "$SRV/$cc.conf" ] || { echo "нет $SRV/$cc.conf"; echo "пул:"; list_cc; exit 1; }
    ;;
esac

if [ "${AWG_DRY:-0}" = 1 ]; then echo "$cc (dry)"; exit 0; fi
echo "$cc" > "$ACTIVE"
install -m 0600 "$SRV/$cc.conf" "$CONF"
# смену адреса туннеля и сброс conntrack на прежний адрес делает awg-hook (PostUp)
systemctl restart amneziawg
echo "$cc ($(grep -m1 "^Endpoint" "$CONF" | awk "{print \$3}"))"

