#!/bin/bash
# vless-exit-geo: определить фактические страны выхода XRAY-серверов.
#
# У серверов подписки IP-эндпоинт обычно релей в РФ, а страна в названии —
# это страна ВЫХОДА. Проверяем честно: по очереди переключаемся на каждый
# сервер, спрашиваем внешний IP через socks, делаем GeoIP и пишем результат
# в subscription.json. В конце возвращаем прежний сервер/транспорт.
#
# Операция заметная (интернет коротко прерывается на каждом сервере),
# поэтому запускается только вручную из панели.
set -u
STATE=${VLESS_STATE:-/var/lib/smart-dpi-vpn/vless}
TRANSPORT_FILE=${VPN_TRANSPORT_FILE:-/var/lib/smart-dpi-vpn/vpn/transport}
TOOL=/usr/local/sbin/vless-tool.py
SWITCH=/usr/local/sbin/vless-switch.sh
URLFILE="$STATE/subscription.url"
LIST="$STATE/subscription.json"
RESULTS=$(mktemp /tmp/vless-exit-XXXXXX.tsv)
trap 'rm -f "$RESULTS"' EXIT

log() { logger -t vless-exit-geo "$*" 2>/dev/null || true; echo "$*"; }
die() { echo "ошибка: $*" >&2; log "ошибка: $*"; exit 1; }

[ "$(id -u)" = 0 ] || die "нужен root"
[ -r "$URLFILE" ] || die "нет сохранённой подписки — сохраните URL в панели"
[ -r "$LIST" ] || die "нет списка серверов подписки"

prev_transport=$(cat "$TRANSPORT_FILE" 2>/dev/null || echo awg)
prev_active=$(sed -n 's#^sub/##p' "$STATE/active" 2>/dev/null | head -n1 || true)
prev_is_link=""
if [ "$prev_transport" = vless ] && [ "$(cat "$STATE/active" 2>/dev/null || true)" = "link" ] \
   && [ -r "$STATE/link.url" ]; then
    prev_is_link=1
fi

mapfile -t candidates < <(python3 - "$LIST" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
for entry in data.get("entries") or []:
    if entry.get("supported"):
        print(f'{entry["index"]}\t{entry.get("name", "")}')
PY
)
total=${#candidates[@]}
[ "$total" -gt 0 ] || die "в подписке нет поддерживаемых серверов"
log "проверяю страны выхода: $total серверов"

done_n=0
for row in "${candidates[@]}"; do
    idx=${row%%$'\t'*}
    name=${row#*$'\t'}
    done_n=$((done_n + 1))
    log "[$done_n/$total] $name (#$idx)"
    if ! "$SWITCH" sub "$URLFILE" --index "$idx" >/dev/null 2>&1; then
        log "  не переключился — пропускаю"
        continue
    fi
    ip=""
    for url in https://ifconfig.me/ip https://api.ipify.org https://ipinfo.io/ip; do
        ip=$(curl -s -m 10 --socks5-hostname 127.0.0.1:10809 "$url" 2>/dev/null | tr -d '[:space:]')
        case "$ip" in
            ""|*[!0-9.]*) ip="" ;;
            *) break ;;
        esac
    done
    if [ -z "$ip" ]; then
        log "  внешний IP не получен — пропускаю"
        continue
    fi
    geo=$(python3 "$TOOL" geo-ip "$ip" 2>/dev/null || true)
    [ -n "$geo" ] || { log "  GeoIP не сработал ($ip)"; continue; }
    code=$(printf '%s' "$geo" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("country_code",""))')
    cname=$(printf '%s' "$geo" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("country",""))')
    log "  exit $ip -> ${code} ${cname}"
    printf '%s\t%s\t%s\t%s\n' "$idx" "$ip" "$code" "$cname" >> "$RESULTS"
done

python3 "$TOOL" exit-update "$LIST" "$RESULTS"

if [ "$prev_is_link" = 1 ]; then
    if ! "$SWITCH" link "$(cat "$STATE/link.url")" >/dev/null 2>&1; then
        log "не смог вернуть ручную ссылку"
    fi
elif [ "$prev_transport" = vless ] && [ -n "$prev_active" ]; then
    if ! "$SWITCH" sub "$URLFILE" --name "$prev_active" >/dev/null 2>&1; then
        log "не смог вернуть «$prev_active», включаю первый рабочий"
        "$SWITCH" sub "$URLFILE" >/dev/null 2>&1 || true
    fi
elif [ "$prev_transport" = awg ]; then
    /usr/local/sbin/vless-off.sh >/dev/null 2>&1 || true
fi
if [ "$prev_is_link" = 1 ]; then
    log "готово: возвращён $prev_transport вручную"
else
    log "готово: возвращён $prev_transport ${prev_active:-(авто)}"
fi
exit 0
