#!/bin/bash
# vless-switch: включить VLESS-транспорт (sing-box) вместо AmneziaWG.
#
#   vless-switch.sh link <vless://...>          # ручной импорт ссылки
#   vless-switch.sh file <path>                # файл: vless:// или outbound.json
#   vless-switch.sh premium <cc> [--slot UUID] # конфиг страны через gateway
#
# Что делает:
#   1. собирает sing-box конфиг (TUN vless0 + socks 127.0.0.1:10809);
#   2. поднимает vless-client.service и ПРОВЕРЯЕТ реальный трафик через socks;
#   3. только при успехе переключает маршрут: останавливает amneziawg,
#      ставит default dev vless0 в table 100 и правила LAN<->vless0 в FORWARD;
#   4. пишет состояние (/var/lib/amnezia/premium/transport = vless).
#
# При неудаче проверки прежний транспорт продолжает работать.
set -u
STATE=${VLESS_STATE:-/var/lib/amnezia/vless}
PREMIUM_STATE=${PREMIUM_STATE:-/var/lib/amnezia/premium}
TOOL=/usr/local/sbin/vless-tool.py
FETCH=/usr/local/sbin/premium_fetch.py
SINGBOX=/opt/sing-box/sing-box
UNIT=vless-client
BAK_ROOT=/var/backups/amnezia-split
PROBE_URL=${VLESS_PROBE_URL:-https://www.google.com/generate_204}

log() { logger -t vless-switch "$*" 2>/dev/null || true; echo "$*"; }
die() { echo "ошибка: $*" >&2; log "ошибка: $*"; exit 1; }

SOURCE=${1:-}
ARG=${2:-}
SLOT_ARGS=""
[ "${3:-}" = "--slot" ] && SLOT_ARGS="--slot ${4:?нужен UUID слота}"
[ -n "$SOURCE" ] || die "укажите источник: link|file|premium"
[ "$(id -u)" = 0 ] || die "нужен root"

[ -x "$SINGBOX" ] || die "нет sing-box: $SINGBOX (запустите packaging/scripts/install-vless.sh)"
[ -x "$TOOL" ] || die "нет $TOOL"
mkdir -p "$STATE"
chmod 700 "$STATE"

LAN_IF=${LAN_IF:-}
if [ -z "$LAN_IF" ] && [ -r /etc/amnezia/split.env ]; then
    # shellcheck disable=SC1091
    . /etc/amnezia/split.env
    LAN_IF=${LAN_IF:-}
fi
[ -n "$LAN_IF" ] || die "не найден LAN_IF (нужен /etc/amnezia/split.env)"

# --- 1. outbound из источника --------------------------------------------
TMP_OB="$STATE/outbound.json.new"
rm -f "$TMP_OB"
case "$SOURCE" in
    link)
        [ -n "$ARG" ] || die "нет vless:// ссылки"
        python3 "$TOOL" link "$ARG" --outbound "$TMP_OB" \
            --config "$STATE/config.json.new" || die "не разобрал ссылку"
        ;;
    file)
        [ -r "$ARG" ] || die "нет файла $ARG"
        python3 "$TOOL" file "$ARG" --outbound "$TMP_OB" \
            --config "$STATE/config.json.new" || die "не собрал outbound из файла"
        ;;
    premium)
        [ -n "$ARG" ] || die "укажите страну"
        # слот: явный --slot или запасной из router-slots (не трогая активный)
        if [ -z "$SLOT_ARGS" ] && [ -r "$PREMIUM_STATE/router-slots" ]; then
            # shellcheck disable=SC1091
            . "$PREMIUM_STATE/router-slots" 2>/dev/null || true
            if [ "${ACTIVE:-A}" = A ] && [ -n "${SLOT_B:-}" ]; then SLOT_ARGS="--slot $SLOT_B"
            elif [ -n "${SLOT_A:-}" ]; then SLOT_ARGS="--slot $SLOT_A"; fi
        fi
        # shellcheck disable=SC2086
        python3 "$FETCH" fetch "$ARG" --proto vless $SLOT_ARGS --out "$TMP_OB" \
            || die "gateway не выдал VLESS-конфиг"
        python3 "$TOOL" build --outbound-file "$TMP_OB" \
            --config "$STATE/config.json.new" || die "не собрал sing-box конфиг"
        ;;
    *) die "неизвестный источник: $SOURCE (link|file|premium)" ;;
esac

# проверка, что sing-box вообще принимает конфиг
"$SINGBOX" check -c "$STATE/config.json.new" || die "sing-box отверг конфиг"

# --- 2. бэкап текущего состояния -----------------------------------------
TS=$(date +%Y%m%d-%H%M%S)
BAK="$BAK_ROOT/vless-$TS"
mkdir -p "$BAK"
for f in outbound.json config.json active; do
    [ -f "$STATE/$f" ] && cp -a "$STATE/$f" "$BAK/" 2>/dev/null
done
[ -f "$PREMIUM_STATE/transport" ] && cp -a "$PREMIUM_STATE/transport" "$BAK/" 2>/dev/null
prev=$(cat "$PREMIUM_STATE/transport" 2>/dev/null || echo awg)

restore_prev() {
    systemctl stop "$UNIT" 2>/dev/null
    for f in outbound.json config.json active; do
        if [ -f "$BAK/$f" ]; then cp -a "$BAK/$f" "$STATE/$f"; fi
    done
    echo "$prev" > "$PREMIUM_STATE/transport"
    if [ "$prev" = awg ]; then
        systemctl start amneziawg 2>/dev/null
    else
        systemctl start "$UNIT" 2>/dev/null
    fi
}

mv -f "$STATE/outbound.json.new" "$STATE/outbound.json" 2>/dev/null || true
mv -f "$STATE/config.json.new" "$STATE/config.json" 2>/dev/null || true
chmod 600 "$STATE/outbound.json" "$STATE/config.json"

# --- 3. поднять клиент и проверить реальный трафик ------------------------
systemctl stop "$UNIT" 2>/dev/null
systemctl start "$UNIT" || { restore_prev; die "vless-client не запустился"; }

tun_up=0
for _ in $(seq 1 15); do
    ip link show vless0 >/dev/null 2>&1 && { tun_up=1; break; }
    sleep 1
done
[ "$tun_up" = 1 ] || { journalctl -u "$UNIT" -n 10 --no-pager 2>/dev/null | tail -10; restore_prev; die "TUN vless0 не поднялся"; }

code=000
for _ in $(seq 1 5); do
    code=$(curl -s -o /dev/null -m 12 -w '%{http_code}' --socks5-hostname 127.0.0.1:10809 "$PROBE_URL" 2>/dev/null)
    case "$code" in 200|204|301|302) break ;; esac
    sleep 2
done
case "$code" in
    200|204|301|302) log "VLESS: проверка трафика ok (HTTP $code)" ;;
    *) journalctl -u "$UNIT" -n 15 --no-pager 2>/dev/null | tail -15
       restore_prev; die "VLESS не проходит проверку трафика (HTTP $code)" ;;
esac

# --- 4. переключить маршрутизацию ----------------------------------------
systemctl stop amneziawg 2>/dev/null || true
for _ in $(seq 1 10); do ip link show awg0 >/dev/null 2>&1 || break; sleep 0.5; done

ip route replace default dev vless0 table 100 || { restore_prev; die "не поставил маршрут в table 100"; }
ip rule show 2>/dev/null | grep -q 'fwmark 0x100/0x100 lookup 100' \
    || ip rule add pref 100 fwmark 0x100/0x100 lookup 100 || { restore_prev; die "не добавил ip rule"; }

if [ -x /usr/local/sbin/ensure-main-forward.sh ]; then
    /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" "$BAK_ROOT" --iface vless0 || true
fi

echo vless > "$PREMIUM_STATE/transport"
case "$SOURCE" in
    premium) echo "premium/$ARG" > "$STATE/active" ;;
    *) echo "$SOURCE" > "$STATE/active" ;;
esac
log "транспорт переключён на VLESS ($SOURCE ${ARG:-})"

# итоговая проверка уже через переключённый транспорт
code=$(curl -s -o /dev/null -m 12 -w '%{http_code}' --socks5-hostname 127.0.0.1:10809 "$PROBE_URL" 2>/dev/null)
log "VLESS активен, проверка: HTTP $code"
exit 0
