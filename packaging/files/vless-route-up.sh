#!/bin/bash
# vless-route-up: вернуть маршрут VPN-трафика в table 100 после старта sing-box.
#
# Вызывается из ExecStartPost vless-client.service. sing-box создаёт TUN
# vless0 не мгновенно, поэтому ждём появления интерфейса (до 10 с): иначе
# `ip route replace` падает с «Cannot find device vless0», и маркированный
# трафик (TSPU/VPN) уходит напрямую мимо туннеля.
#
# Если активен транспорт AWG — table 100 принадлежит awg0, ничего не трогаем.
#
# Переменные для тестов: VLESS_TRANSPORT_FILE, VLESS_ENSURE_FORWARD.
set -u
TRANSPORT_FILE=${VLESS_TRANSPORT_FILE:-/var/lib/smart-dpi-vpn/vpn/transport}
ENSURE_FORWARD=${VLESS_ENSURE_FORWARD:-/usr/local/sbin/ensure-main-forward.sh}

if [ "$(cat "$TRANSPORT_FILE" 2>/dev/null || echo awg)" != "vless" ]; then
    exit 0
fi

for _ in $(seq 1 40); do
    ip link show vless0 >/dev/null 2>&1 && break
    sleep 0.25
done
if ! ip link show vless0 >/dev/null 2>&1; then
    logger -t vless-client "vless0 не появился за 10 с — маршрут table 100 не выставлен" 2>/dev/null || true
    exit 1
fi

ip route replace default dev vless0 table 100 || exit 1
ip rule show 2>/dev/null | grep -q 'fwmark 0x100/0x100 lookup 100' || \
    ip rule add pref 100 fwmark 0x100/0x100 lookup 100 || true
if [ -n "$ENSURE_FORWARD" ] && [ -x "$ENSURE_FORWARD" ]; then
    "$ENSURE_FORWARD" --iface vless0 >/dev/null 2>&1 || true
fi
exit 0
