#!/bin/bash
# retry-relay-run: запуск retry-relay с туннелем по активному транспорту.
#   transport=vless → retry через SOCKS sing-box 127.0.0.1:10809;
#   transport=awg   → retry через интерфейс awg0 (SO_BINDTODEVICE).
# Вызывается из retry-relay.service; перезапускать relay при смене транспорта.
set -u
TRANSPORT=$(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)
ARGS=(
    --listen 0.0.0.0:11080
    --status /run/retry-relay/status.json
    --events /run/retry-relay/events.jsonl
    --learned /var/lib/smart-dpi-vpn/vpn/relay-learned.jsonl
    --vpn-domains /var/lib/smart-dpi-vpn/vpn/domains.txt
    --tunnel-only-domains /var/lib/smart-dpi-vpn/vpn/manual-domains.txt
    --hopeless-file /var/lib/smart-dpi-vpn/vpn/hopeless.txt
    --settings-file /var/lib/smart-dpi-vpn/vpn/settings.json
)
if [ "$TRANSPORT" = "awg" ]; then
    ARGS+=(--bind-iface awg0)
else
    ARGS+=(--socks 127.0.0.1:10809)
fi
exec /usr/bin/python3 /usr/local/sbin/retry-relay.py "${ARGS[@]}"
