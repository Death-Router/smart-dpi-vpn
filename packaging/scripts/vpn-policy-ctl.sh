#!/bin/bash
# vpn-policy-ctl: fail-closed / fail-open для VPN-трафика (mark 0x100).
#
#   vpn-policy-ctl.sh apply | status
#
# fail_policy=closed (по умолчанию): если активный туннель мёртв (в table 100
# нет default dev или интерфейс не UP) — помеченные пакеты УДЕРЖИВАЮТСЯ
# (drop в table inet vpn_hold), без утечки в WAN.
# fail_policy=open: таблица удержания снимается — трафик идёт напрямую.
# Таблица vpn_hold: prerouting/output priority dstnat - 4 (после
# классификатора awg_split на dstnat - 5, который ставит mark 0x100).
# Настройки: /var/lib/smart-dpi-vpn/vpn/settings.json (fail_policy).
set -u
SETTINGS=${VPN_POLICY_SETTINGS:-/var/lib/smart-dpi-vpn/vpn/settings.json}
STATE=${VPN_POLICY_STATE:-/var/lib/smart-dpi-vpn/vpn/policy-state.json}
TABLE=vpn_hold

policy=$(python3 - "$SETTINGS" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    value = data.get("fail_policy", "closed") if isinstance(data, dict) else "closed"
    print(value if value in ("closed", "open") else "closed")
except Exception:
    print("closed")
PY
)

dev=$(ip route show table 100 2>/dev/null | awk '$1=="default" && $2=="dev" {print $3; exit}')
healthy=0
if [ -n "$dev" ] && ip link show dev "$dev" 2>/dev/null | grep -qE 'state UP|UP,LOWER_UP'; then
    healthy=1
fi
hold=0
if [ "$policy" = "closed" ] && [ "$healthy" = 0 ]; then
    hold=1
fi

case "${1:-apply}" in
    apply)
        if [ "$hold" = 1 ]; then
            if ! nft list table inet "$TABLE" >/dev/null 2>&1; then
                nft -f - <<EOF || { echo "vpn-policy: не удалось создать $TABLE" >&2; exit 1; }
table inet $TABLE {
    chain prerouting {
        type filter hook prerouting priority dstnat - 4; policy accept;
        meta mark & 0x100 != 0 counter drop
    }
    chain output {
        type filter hook output priority dstnat - 4; policy accept;
        meta mark & 0x100 != 0 counter drop
    }
}
EOF
                logger -t vpn-policy "fail-closed: туннель (${dev:-нет}) недоступен — VPN-трафик удерживается (drop)" 2>/dev/null || true
            fi
        else
            if nft list table inet "$TABLE" >/dev/null 2>&1; then
                nft delete table inet "$TABLE"
                logger -t vpn-policy "удержание снято (policy=$policy tunnel=${dev:-нет} healthy=$healthy)" 2>/dev/null || true
            fi
        fi
        ;;
    status)
        ;;
    *)
        echo "использование: $0 apply|status" >&2
        exit 2
        ;;
esac

mkdir -p "$(dirname "$STATE")" 2>/dev/null || true
if [ -d "$(dirname "$STATE")" ]; then
    printf '{"ts": %s, "policy": "%s", "tunnel_dev": "%s", "healthy": %s, "hold": %s}\n' \
        "$(date +%s)" "$policy" "$dev" "$healthy" "$hold" > "$STATE" 2>/dev/null || true
    chmod 640 "$STATE" 2>/dev/null || true
fi
if [ "${1:-apply}" = "status" ]; then
    cat "$STATE" 2>/dev/null || echo "нет состояния"
    nft list table inet "$TABLE" 2>/dev/null || echo "vpn_hold: нет"
fi
exit 0
