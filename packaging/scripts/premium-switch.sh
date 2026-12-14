#!/bin/bash
# premium-switch: переключить активный сервер на страну через gateway.
#
#   premium-switch.sh <cc> [--no-test]
#
# Модель как в приложении Amnezia: один активный конфиг. У роутера два слота
# (installation_uuid): активный и запасной. Новый конфиг выдаётся в запасной
# слот, проверяется на временном awgtest и только потом ставится в awg0.conf.
# Так текущий туннель не рвётся, пока новый не подтверждён.
#
# Состояние: /var/lib/amnezia/premium/{router-slots,active_country,history,status-<cc>}
set -u
CC=${1:-}
[ -n "$CC" ] || { echo "укажите страну"; exit 2; }
NO_TEST=0
[ "${2:-}" = "--no-test" ] && NO_TEST=1

STATE=${PREMIUM_STATE:-/var/lib/amnezia/premium}
SLOTS=$STATE/router-slots
TOOL=${PREMIUM_TOOL:-/usr/local/sbin/premium_fetch.py}
CONF=/etc/amnezia/amneziawg/awg0.conf
LAST_GOOD=$STATE/last-good.conf
IF=awgtest

mkdir -p "$STATE"
# Лог gateway: в нём бывают идентификаторы конфигов — только для root.
LOG=${PREMIUM_SWITCH_LOG:-/tmp/premium-switch.log}
: >> "$LOG" 2>/dev/null && chmod 600 "$LOG" 2>/dev/null || true
if [ -f "$STATE/freeze" ]; then
    echo "переключение заморожено: $(cat "$STATE/freeze")"
    exit 7
fi
# shellcheck disable=SC1090
. "$SLOTS" 2>/dev/null || true
: "${SLOT_A:?нет SLOT_A в $SLOTS}" "${SLOT_B:?нет SLOT_B в $SLOTS}"
ACTIVE=${ACTIVE:-A}

if [ "$ACTIVE" = A ]; then SPARE=$SLOT_B; else SPARE=$SLOT_A; fi

log() { logger -t premium-switch "$*" 2>/dev/null || true; echo "$*"; }
mark() { echo "$1 $(date +%s)" > "$STATE/status-$CC"; }

TMP=$(mktemp /tmp/premium-$CC-XXXXXX.conf)
cleanup() {
    ip route del 1.1.1.1/32 dev "$IF" 2>/dev/null
    awg-quick down "$IF" >/dev/null 2>&1
    ip link del "$IF" 2>/dev/null
    rm -f "/etc/amnezia/amneziawg/$IF.conf" "$TMP"
}
trap cleanup EXIT

log "получаю конфиг $CC (слот $SPARE)"
if ! python3 "$TOOL" fetch "$CC" --slot "$SPARE" --out "$TMP" >>"$LOG" 2>&1; then
    log "$CC: gateway не выдал конфиг (см. $LOG)"
    mark fail
    exit 3
fi

# endpoint страны — для фоновых пингов (сам конфиг может и не подняться)
EP=$(awk '$1=="Endpoint"{print $3; exit}' "$TMP" | tr -d '[]\r\n')
[ -n "$EP" ] && echo "$EP" > "$STATE/endpoint-$CC"

test_conf() {
    local hs=0
    cp "$TMP" "/etc/amnezia/amneziawg/$IF.conf"
    sed -i '/^PostUp/d;/^PostDown/d' "/etc/amnezia/amneziawg/$IF.conf"
    chmod 600 "/etc/amnezia/amneziawg/$IF.conf"
    if ! awg-quick up "$IF" >>"$LOG" 2>&1; then
        return 1
    fi
    ip route replace 1.1.1.1/32 dev "$IF" 2>/dev/null
    for _ in $(seq 1 15); do
        ping -c 1 -W 1 1.1.1.1 >/dev/null 2>&1
        hs=$(awg show "$IF" latest-handshakes 2>/dev/null | awk 'NR==1{print $2+0}')
        [ "$hs" != 0 ] && break
        sleep 1
    done
    [ "$hs" != 0 ]
}

# gateway-конфиг должен нести хуки; если поле когда-нибудь пропадёт — добавим
ensure_hooks() {
    grep -q '^PostUp' "$1" && return 0
    sed -i '/^\[Interface\]/a PostUp = /usr/local/sbin/awg-hook.sh up\nPostDown = /usr/local/sbin/awg-hook.sh down' "$1"
    log "в конфиг добавлены PostUp/PostDown"
}

ensure_hooks "$TMP"

if [ "$NO_TEST" = 0 ]; then
    if ! test_conf; then
        log "$CC: конфиг получен, но handshake нет — оставляю текущий сервер"
        mark fail
        exit 4
    fi
    log "$CC: handshake есть, переключаю"
fi

cp -a "$CONF" "$LAST_GOOD" 2>/dev/null || true
[ -s "$STATE/active_country" ] && cp "$STATE/active_country" "$STATE/last-good.country"
install -m 600 -o root -g root "$TMP" "$CONF"
if ! systemctl restart amneziawg; then
    log "amneziawg не перезапустился — откат"
    [ -f "$LAST_GOOD" ] && install -m 600 "$LAST_GOOD" "$CONF" && systemctl restart amneziawg
    mark fail
    exit 5
fi

hs=0
for _ in $(seq 1 20); do
    hs=$(awg show awg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2+0}')
    [ "$hs" != 0 ] && break
    sleep 1
done
if [ "$hs" = 0 ]; then
    log "$CC: после перезапуска handshake нет — откат"
    [ -f "$LAST_GOOD" ] && install -m 600 "$LAST_GOOD" "$CONF" && systemctl restart amneziawg
    mark fail
    exit 6
fi

if [ "$ACTIVE" = A ]; then ACTIVE=B; else ACTIVE=A; fi
{
    echo "SLOT_A=$SLOT_A"
    echo "SLOT_B=$SLOT_B"
    echo "ACTIVE=$ACTIVE"
} > "$SLOTS"
chmod 600 "$SLOTS"
echo "$CC" > "$STATE/active_country"
echo "$(date +%s) $CC" >> "$STATE/history"
mark ok
log "активен $CC (слот $SPARE), handshake есть"
exit 0




