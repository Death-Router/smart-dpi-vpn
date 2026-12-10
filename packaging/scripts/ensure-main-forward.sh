#!/bin/bash
# ensure-main-forward: разрешить транзит LAN <-> awg0 в ОСНОВНОМ firewall.
#
# Зачем: accept в нашей base-цепочке (inet awg_split, priority filter-5)
# не финален. Пакет затем попадает в основную FORWARD (priority filter)
# с политикой drop и умирает ДО postrouting — поэтому NAT/masquerade
# не срабатывает, а счётчик нашей forward_accept при этом растёт.
#
#   ensure-main-forward.sh <LAN_IF> [BACKUP_DIR]
set -u
LAN_IF=${1:?укажите LAN-интерфейс}
BAK_ROOT=${2:-/var/backups/amnezia-split}
CONF=/etc/nftables.conf

tbl=""
for t in "ip filter" "inet filter"; do
    if nft list chain $t FORWARD >/dev/null 2>&1; then tbl=$t; break; fi
done
if [ -z "$tbl" ]; then
    echo "основная цепочка FORWARD (ip filter / inet filter) не найдена — пропуск"
    exit 0
fi

if nft list chain $tbl FORWARD | grep -q 'awg0'; then
    echo "основной FORWARD уже разрешает awg0"
    exit 0
fi

nft insert rule $tbl FORWARD iifname "$LAN_IF" oifname "awg0" counter accept
nft insert rule $tbl FORWARD iifname "awg0" oifname "$LAN_IF" ct state established,related counter accept
echo "добавлены правила в $tbl FORWARD (runtime): LAN=$LAN_IF"

if [ -f "$CONF" ] && ! grep -q 'oifname "awg0"' "$CONF"; then
    mkdir -p "$BAK_ROOT"
    cp -a "$CONF" "$BAK_ROOT/nftables.conf.$(date +%Y%m%d-%H%M%S)"
    awk -v lan="$LAN_IF" '
        { print }
        /chain[[:space:]]+FORWARD[[:space:]]*\{/ && !done {
            printf "\t\tiifname \"%s\" oifname \"awg0\" counter accept\n", lan
            printf "\t\tiifname \"awg0\" oifname \"%s\" ct state established,related counter accept\n", lan
            done = 1
        }
    ' "$CONF" > "$CONF.tmp" && mv "$CONF.tmp" "$CONF"
    echo "правило сохранено в $CONF (переживёт перезагрузку)"
fi
