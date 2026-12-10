#!/bin/bash
# awg-select: пул VPN-серверов Amnezia Premium (страны).
#
#   awg-select.sh list        — коды серверов в пуле
#   awg-select.sh status      — активная страна (код)
#   awg-select.sh pool        — таблица: ok/fail/состояние
#   awg-select.sh disabled    — отключённые серверы (servers-disabled)
#   awg-select.sh enable <cc> — вернуть сервер в пул
#   awg-select.sh disable <cc>— убрать сервер из пула (кроме активного)
#   awg-select.sh <cc>        — переключиться на страну
#   awg-select.sh next        — следующая ЖИВАЯ по кругу (с памятью о мёртвых)
#   awg-select.sh ok [cc]     — отметить сервер живым (по умолчанию активный)
#   awg-select.sh fail [cc]   — отметить сервер мёртвым (по умолчанию активный)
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
    cc="${1:-}"
    [ -n "$cc" ] || { echo "укажите страну"; exit 1; }
    [ -f "$SRV/$cc.conf" ] || { echo "нет $SRV/$cc.conf"; echo "пул:"; list_cc; exit 1; }
    ;;
esac

if [ "${AWG_DRY:-0}" = 1 ]; then echo "$cc (dry)"; exit 0; fi
old_addr=$(grep -m1 "^Address" "$CONF" 2>/dev/null | cut -d= -f2 | tr -d " ")
echo "$cc" > "$ACTIVE"
install -m 0600 "$SRV/$cc.conf" "$CONF"
systemctl restart amneziawg
# старые записи на прежний адрес туннеля больше не нужны
if [ -n "${old_addr:-}" ] && command -v conntrack >/dev/null 2>&1; then
    conntrack -D --reply-dst "${old_addr%%/*}" 2>/dev/null || true
fi
echo "$cc ($(grep -m1 "^Endpoint" "$CONF" | awk "{print \$3}"))"
