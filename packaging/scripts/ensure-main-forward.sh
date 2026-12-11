#!/bin/bash
# ensure-main-forward: разрешить транзит LAN <-> awg0 в ОСНОВНОМ firewall.
#
# Зачем: accept в нашей base-цепочке (inet awg_split, priority filter-5)
# не финален. Пакет затем попадает в основную FORWARD (priority filter)
# с политикой drop и умирает ДО postrouting — поэтому NAT/masquerade
# не срабатывает, а счётчик нашей forward_accept при этом растёт.
#
#   ensure-main-forward.sh <LAN_IF> [BACKUP_DIR]
#
# Идемпотентность считается по каждому правилу отдельно: наличие прямого
# LAN→awg0 не мешает добавить обратное awg0→LAN (и наоборот). Лишние копии
# наших правил, оставшиеся от старых прогонов, схлопываются в одну.
# AWG_NFTABLES_CONF подменяет путь к конфигу (нужно тестам).
set -u
LAN_IF=${1:?укажите LAN-интерфейс}
BAK_ROOT=${2:-/var/backups/amnezia-split}
CONF=${AWG_NFTABLES_CONF:-/etc/nftables.conf}

FWD_RULE="iifname \"$LAN_IF\" oifname \"awg0\""
REV_RULE="iifname \"awg0\" oifname \"$LAN_IF\""

tbl=""
for t in "ip filter" "inet filter"; do
    if nft list chain $t FORWARD >/dev/null 2>&1; then tbl=$t; break; fi
done
if [ -z "$tbl" ]; then
    echo "основная цепочка FORWARD (ip filter / inet filter) не найдена — пропуск"
    exit 0
fi

# handles всех экземпляров правила (в порядке цепочки), по фиксированной подстроке
rule_handles() {
    nft -a list chain $tbl FORWARD 2>/dev/null \
        | grep -F -- "$1" \
        | sed -n 's/.*# handle \([0-9][0-9]*\).*/\1/p'
}

# оставить первый экземпляр правила, остальные удалить
dedupe_rule() {
    local handles h first=1
    handles=$(rule_handles "$1")
    while IFS= read -r h; do
        [ -n "$h" ] || continue
        if [ "$first" = 1 ]; then first=0; continue; fi
        if nft delete rule $tbl FORWARD handle "$h" 2>/dev/null; then
            echo "удалён дубль правила $1 (handle $h)"
        fi
    done <<< "$handles"
}

if [ -z "$(rule_handles "$FWD_RULE")" ]; then
    nft insert rule $tbl FORWARD iifname "$LAN_IF" oifname "awg0" counter accept \
        && echo "добавлено правило LAN→awg0 (runtime)"
fi
if [ -z "$(rule_handles "$REV_RULE")" ]; then
    nft insert rule $tbl FORWARD iifname "awg0" oifname "$LAN_IF" \
        ct state established,related counter accept \
        && echo "добавлено правило awg0→LAN (runtime)"
fi
dedupe_rule "$FWD_RULE"
dedupe_rule "$REV_RULE"

if [ ! -f "$CONF" ]; then
    echo "нет $CONF — правила только в runtime"
    exit 0
fi

need_fwd=0
need_rev=0
grep -qF -- "$FWD_RULE" "$CONF" || need_fwd=1
grep -qF -- "$REV_RULE" "$CONF" || need_rev=1

if [ "$need_fwd" = 0 ] && [ "$need_rev" = 0 ]; then
    echo "основной FORWARD уже разрешает awg0 (runtime + $CONF)"
    exit 0
fi

if ! grep -qE 'chain[[:space:]]+FORWARD[[:space:]]*\{' "$CONF"; then
    echo "в $CONF нет chain FORWARD — правила только в runtime"
    exit 0
fi

mkdir -p "$BAK_ROOT"
cp -a "$CONF" "$BAK_ROOT/nftables.conf.$(date +%Y%m%d-%H%M%S)"

if awk -v lan="$LAN_IF" -v nf="$need_fwd" -v nr="$need_rev" '
    function emit() {
        if (nf) printf "\t\tiifname \"%s\" oifname \"awg0\" counter accept\n", lan
        if (nr) printf "\t\tiifname \"awg0\" oifname \"%s\" ct state established,related counter accept\n", lan
    }
    {
        # закрытие цепочки без объявления hook — вставляем перед ним
        if (inch && !done && $0 ~ /^[[:space:]]*\}/) { emit(); done = 1 }
        print
        if (!inch && $0 ~ /chain[[:space:]]+FORWARD[[:space:]]*\{/) {
            inch = 1
        } else if (inch && !done && $0 ~ /type[[:space:]]+filter[[:space:]]+hook[[:space:]]+forward/) {
            emit(); done = 1
        }
    }
' "$CONF" > "$CONF.tmp"; then
    mv "$CONF.tmp" "$CONF"
    echo "правило(а) сохранено в $CONF (переживёт перезагрузку)"
else
    rm -f "$CONF.tmp"
    echo "не удалось обновить $CONF — правила только в runtime" >&2
    exit 1
fi
