#!/bin/bash
# vpn-restore-internet: аварийное восстановление штатного (прямого) интернета.
#
# Используется кнопкой «Восстановить штатный интернет» в панели и вручную:
#   sudo /usr/local/sbin/vpn-restore-internet.sh
#
# Что делает (идемпотентно, best-effort):
#   1. останавливает vpn-core.timer/service (чтобы ядро не пересоздало hold);
#   2. останавливает retry-relay и удаляет nft-таблицы retry_relay и vpn_hold;
#   3. останавливает vless-client и amneziawg, чистит table 100;
#   4. восстанавливает основной default-маршрут через WAN (если пропал);
#   5. убирает DNS-блок vpn-core из /etc/dnsmasq.conf (если был vpn_for_targets);
#   6. проверяет dnsmasq и пишет состояние в /var/lib/smart-dpi-vpn/vpn/restore-state.json.
#
# Zapret2 не трогаем: штатный интернет — это прямой WAN (с текущим DPI-обходом).
# Настройки/списки/серверы/реестр не удаляются — только останавливаются сервисы.
set -u

LOG_TAG=vpn-restore
STATE=/var/lib/smart-dpi-vpn/vpn/restore-state.json
ENV_FILE=/etc/smart-dpi-vpn/split.env

log() { logger -t "$LOG_TAG" "$*" 2>/dev/null || true; echo "$*"; }

[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }

WAN_IF=""
WAN_GW=""
# shellcheck disable=SC1090
[ -r "$ENV_FILE" ] && . "$ENV_FILE"
WAN_IF=${WAN_IF:-}
WAN_GW=${WAN_GW:-}

log "аварийное восстановление штатного интернета…"

# 1. Ядро — первым: иначе следующий тик снова создаст vpn_hold.
systemctl stop vpn-core.timer vpn-core.service 2>/dev/null || true

# 2. Relay и таблицы перехвата/удержания.
systemctl stop retry-relay.service 2>/dev/null || true
nft delete table inet retry_relay 2>/dev/null || true
nft delete table inet vpn_hold 2>/dev/null || true

# 3. Туннели и маршрут таблицы 100.
systemctl stop vless-client.service amneziawg.service 2>/dev/null || true
ip route flush table 100 2>/dev/null || true

# 4. Основной маршрут через WAN (если пропал).
if [ -n "$WAN_IF" ]; then
    if [ -n "$WAN_GW" ]; then
        ip route show default 2>/dev/null | grep -q "dev $WAN_IF" || \
            ip route replace default via "$WAN_GW" dev "$WAN_IF" 2>/dev/null || true
    else
        ip route show default 2>/dev/null | grep -q "dev $WAN_IF" || \
            ip route replace default dev "$WAN_IF" 2>/dev/null || true
    fi
fi

# 5. DNS-блок vpn-core (server=/домен/127.0.0.1#5354) — только если есть.
if grep -q '# >>> vpn-core dns >>>' /etc/dnsmasq.conf 2>/dev/null; then
    cp -a /etc/dnsmasq.conf "/etc/dnsmasq.conf.bak-restore-$(date +%Y%m%d-%H%M%S)" 2>/dev/null || true
    python3 - <<'PY'
from pathlib import Path
p = Path("/etc/dnsmasq.conf")
out = []
skip = False
for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
    s = line.strip()
    if s == "# >>> vpn-core dns >>>":
        skip = True
        continue
    if s == "# <<< vpn-core dns <<<":
        skip = False
        continue
    if not skip:
        out.append(line)
p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
PY
    systemctl reload dnsmasq 2>/dev/null || systemctl restart dnsmasq 2>/dev/null || true
fi

# 6. DNS должен быть жив; watchdog relay (если включён) видит relay остановленным
#    и сам не вернёт перехват. На всякий случай снимаем таблицы ещё раз.
systemctl is-active --quiet dnsmasq || systemctl start dnsmasq 2>/dev/null || true
sleep 1
nft delete table inet retry_relay 2>/dev/null || true
nft delete table inet vpn_hold 2>/dev/null || true

# 7. Итоговая проверка и состояние для панели.
route=$(ip route show default 2>/dev/null | head -1 || true)
t100=$(ip route show table 100 2>/dev/null | wc -l | tr -d ' ' || echo 0)
pending=$(nft list tables 2>/dev/null | grep -cE 'retry_relay|vpn_hold' || true)
ts=$(date +%s)

if [ -n "$route" ] && [ "$t100" = "0" ] && [ "$pending" = "0" ]; then
    ok=true
    log "Штатный интернет восстановлен: VPN/relay/ядро остановлены, перехват и удержание сняты"
else
    ok=false
    log "Внимание: восстановление неполное (route='$route', table100=$t100, pending=$pending)"
fi

mkdir -p "$(dirname "$STATE")" 2>/dev/null || true
printf '{"ts": %s, "ok": %s, "action": "restore-internet", "route": "%s", "table100": %s, "pending_tables": %s}\n' \
    "$ts" "$ok" "$(printf '%s' "$route" | sed 's/"/\\"/g')" "$t100" "$pending" > "$STATE" 2>/dev/null || true

[ "$ok" = true ] && exit 0
exit 1
