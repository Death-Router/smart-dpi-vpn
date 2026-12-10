#!/bin/bash
# awg-select: пул VPN-серверов Amnezia Premium (страны).
#   awg-select.sh list     — что есть в пуле
#   awg-select.sh status   — активная страна
#   awg-select.sh <cc>     — переключиться на страну (gl, eg, md, ...)
#   awg-select.sh next     — следующая по кругу
# Конфиги пула: /etc/amnezia/amneziawg/servers/<cc>.conf (600).
# Переключение = подмена awg0.conf + рестарт amneziawg; awg-hook сам
# пересоздаёт таблицу 100, /32 на endpoint, NAT и nozapret.
set -u
SRV=/etc/amnezia/amneziawg/servers
CONF=/etc/amnezia/amneziawg/awg0.conf
ACTIVE=/var/lib/amnezia/active_server
mkdir -p "$(dirname "$ACTIVE")"

list_cc() { ls "$SRV"/*.conf 2>/dev/null | xargs -r -n1 basename | sed "s/\.conf$//"; }

case "${1:-}" in
list)   list_cc; exit 0 ;;
status) cat "$ACTIVE" 2>/dev/null || echo "?"; exit 0 ;;
esac

mapfile -t servers < <(list_cc)
[ ${#servers[@]} -gt 0 ] || { echo "пул пуст: $SRV"; exit 1; }
current=$(cat "$ACTIVE" 2>/dev/null || echo "${servers[0]}")

case "${1:-}" in
next)
    idx=-1
    for i in "${!servers[@]}"; do [ "${servers[$i]}" = "$current" ] && idx=$i; done
    [ "$idx" -lt 0 ] && idx=-1
    cc=${servers[$(( (idx+1) % ${#servers[@]} ))]}
    ;;
*)
    cc="$1"
    [ -f "$SRV/$cc.conf" ] || { echo "нет $SRV/$cc.conf"; echo "пул:"; list_cc; exit 1; }
    ;;
esac

echo "$cc" > "$ACTIVE"
install -m 0600 "$SRV/$cc.conf" "$CONF"
systemctl restart amneziawg
echo "$cc ($(grep -m1 "^Endpoint" "$CONF" | awk "{print \$3}"))"
