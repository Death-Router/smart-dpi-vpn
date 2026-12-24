#!/bin/bash
# awg-probe: проверить, поднимается ли AmneziaWG по текущему awg0.conf,
# НЕ переключая активный транспорт (VLESS продолжает работать).
#
# Поднимает конфиг на временном интерфейсе awgprobe с Table=off (никаких
# маршрутов/правил/DNS), гоняет один пакет через TEST-NET-1 (192.0.2.1) и смотрит, пришёл
# ли handshake. Код возврата: 0 — поднялся, 1 — не поднялся, 2 — нет конфига.
#
# Переменные для тестов:
#   AWG_PROBE_CONF  исходный конфиг (по умолчанию awg0.conf)
#   AWG_PROBE_IF    имя временного интерфейса (awgprobe)
#   AWG_PROBE_DIR   каталог конфигов (по умолчанию /etc/amnezia/amneziawg)
set -u
CONF=${AWG_PROBE_CONF:-/etc/amnezia/amneziawg/awg0.conf}
# TEST-NET-1: служебный адрес, чтобы не трогать маршрут до резолверов (1.1.1.1)
TARGET=${AWG_PROBE_TARGET:-192.0.2.1}
IF=${AWG_PROBE_IF:-awgprobe}
DIR=${AWG_PROBE_DIR:-/etc/amnezia/amneziawg}
TMP=$(mktemp /tmp/awgprobe-XXXXXX.conf) || exit 2
PROBE_CONF="$DIR/$IF.conf"
# Одновременно может идти проба из vpn-smart и из перебора стран — сериализуем,
# чтобы временные маршруты не перебивали друг друга.
LOCK=${AWG_PROBE_LOCK:-/run/awg-probe.lock}
exec 8>"$LOCK" 2>/dev/null || true
flock -w 30 8 2>/dev/null || true
cleanup() {
    ip route del "$TARGET"/32 dev "$IF" 2>/dev/null
    awg-quick down "$IF" >/dev/null 2>&1
    rm -f "$TMP" "$PROBE_CONF"
}
trap cleanup EXIT

[ -r "$CONF" ] || exit 2

# Без любых хуков (PreUp/PostUp/PreDown/PostDown)/DNS/SaveConfig/Table и с
# Table = off: проверяем только handshake, не трогая маршрутизацию, DNS и
# таблицу 100. Ключи сравниваем без учёта регистра и пробелов вокруг «=».
awk '
    /^[[:space:]]*\[Interface\][[:space:]]*$/ { print; print "Table = off"; next }
    {
        line=$0
        if (line ~ /^[[:space:]]*[#;]/) { print; next }
        key=line
        sub(/=.*/, "", key)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)
        key=tolower(key)
        if (key == "dns" || key == "saveconfig" || key == "table") next
        if (key ~ /^(pre|post)?(up|down)$/) next
        print
    }
' "$CONF" > "$TMP" || exit 2
mkdir -p "$DIR" 2>/dev/null
install -m 600 "$TMP" "$PROBE_CONF" || exit 2

# остатки прошлого запуска
awg-quick down "$IF" >/dev/null 2>&1
ip link del "$IF" >/dev/null 2>&1

awg-quick up "$IF" >/dev/null 2>&1 || exit 1
ip route replace "$TARGET"/32 dev "$IF" 2>/dev/null || exit 1

for _ in $(seq 1 10); do
    ping -c 1 -W 1 "$TARGET" >/dev/null 2>&1 || true
    hs=$(awg show "$IF" latest-handshakes 2>/dev/null | awk 'NR==1{print $2+0}')
    [ "$hs" != 0 ] && exit 0
    sleep 1
done
exit 1
