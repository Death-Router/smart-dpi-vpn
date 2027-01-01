#!/bin/bash
# ensure-main-forward: разрешить транзит LAN <-> awg0 в ОСНОВНОМ firewall.
#
# Зачем: accept в нашей base-цепочке (inet awg_split, priority filter-5)
# не финален. Пакет затем попадает в основную FORWARD (priority filter)
# с политикой drop и умирает ДО postrouting — поэтому NAT/masquerade
# не срабатывает, а счётчик нашей forward_accept при этом растёт.
#
#   ensure-main-forward.sh <LAN_IF> [BACKUP_DIR] [--remove] [--iface NAME]
#
# Правила живут только в runtime: их добавляет установщик, повторно —
# awg-hook при каждом подъёме туннеля и drop-in nftables.service после
# загрузки/reload. В /etc/nftables.conf ничего не дописывается.
# --remove снимает наши правила и заодно вычищает строки, которые
# старые версии установщика добавляли в конфиг (точное совпадение, не по
# подстроке — чужие правила с awg0, например NAT, не затрагиваются).
# --iface переключает интерфейс туннеля (по умолчанию awg0; vless-switch
# использует --iface vless0 для VLESS-транспорта).
set -u
LAN_IF=""
BAK_ROOT=/var/backups/smart-dpi-vpn
IFACE=awg0
ACTION=ensure
_bak_given=0
while [ $# -gt 0 ]; do
    case "$1" in
        --remove) ACTION=remove ;;
        --prune-config) ACTION=prune ;;
        --iface) shift; IFACE=${1:-} ;;
        *)
            if [ -z "$LAN_IF" ]; then LAN_IF=$1
            elif [ "$_bak_given" = 0 ]; then BAK_ROOT=$1; _bak_given=1
            else echo "неизвестный аргумент: $1" >&2; exit 2
            fi
            ;;
    esac
    shift
done
if [ -z "$LAN_IF" ] && [ -r /etc/smart-dpi-vpn/split.env ]; then
    . /etc/smart-dpi-vpn/split.env
    LAN_IF=${LAN_IF:-}
fi
[ -n "$LAN_IF" ] || { echo "не задан LAN-интерфейс" >&2; exit 2; }
[ -n "$IFACE" ] || { echo "пустое имя интерфейса (--iface)" >&2; exit 2; }
CONF=${AWG_NFTABLES_CONF:-/etc/nftables.conf}

FWD_RULE="iifname \"$LAN_IF\" oifname \"$IFACE\""
REV_RULE="iifname \"$IFACE\" oifname \"$LAN_IF\""

# ровно те строки, которые дописывали старые версии установщика
FWD_LEGACY="iifname \"$LAN_IF\" oifname \"awg0\" counter accept"
REV_LEGACY="iifname \"awg0\" oifname \"$LAN_IF\" ct state established,related counter accept"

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

# удалить все наши правила из runtime
remove_rules() {
    local h removed=0
    for h in $(rule_handles "$FWD_RULE") $(rule_handles "$REV_RULE"); do
        if nft delete rule $tbl FORWARD handle "$h" 2>/dev/null; then
            removed=$((removed + 1))
        fi
    done
    [ "$removed" -gt 0 ] && echo "удалено правил LAN↔awg0: $removed"
}

# вычистить из /etc/nftables.conf только точные строки старых версий
prune_legacy_config() {
    [ -f "$CONF" ] || return 0
    grep -qF -- "$FWD_LEGACY" "$CONF" || grep -qF -- "$REV_LEGACY" "$CONF" || return 0
    mkdir -p "$BAK_ROOT"
    cp -a "$CONF" "$BAK_ROOT/nftables.conf.$(date +%Y%m%d-%H%M%S)"
    if awk -v a="$FWD_LEGACY" -v b="$REV_LEGACY" '
        {
            line = $0
            sub(/^[ \t]+/, "", line)
            sub(/[ \t]+$/, "", line)
            if (line == a || line == b) next
            print
        }
    ' "$CONF" > "$CONF.tmp"; then
        mv "$CONF.tmp" "$CONF"
        echo "удалены устаревшие строки awg0 из $CONF (правила теперь только в runtime)"
    else
        rm -f "$CONF.tmp"
        echo "не удалось почистить $CONF — правила только в runtime" >&2
    fi
}

if [ "$ACTION" = remove ]; then
    remove_rules
    [ "$IFACE" = awg0 ] && prune_legacy_config
    exit 0
fi
if [ "$ACTION" = prune ]; then
    [ "$IFACE" = awg0 ] && prune_legacy_config
    exit 0
fi

if [ -z "$(rule_handles "$FWD_RULE")" ]; then
    nft insert rule $tbl FORWARD iifname "$LAN_IF" oifname "$IFACE" counter accept \
        && echo "добавлено правило LAN→$IFACE (runtime)"
fi
if [ -z "$(rule_handles "$REV_RULE")" ]; then
    nft insert rule $tbl FORWARD iifname "$IFACE" oifname "$LAN_IF" \
        ct state established,related counter accept \
        && echo "добавлено правило $IFACE→LAN (runtime)"
fi
dedupe_rule "$FWD_RULE"
dedupe_rule "$REV_RULE"

# VLESS-транспорт: правила LAN<->vless0 тоже живут только в runtime,
# поэтому при обычном ensure для awg0 возвращаем и их.
if [ "$IFACE" = awg0 ] \
   && [ "$(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)" = vless ]; then
    bash "$0" "$LAN_IF" "$BAK_ROOT" --iface vless0 >/dev/null 2>&1 || true
fi
exit 0
