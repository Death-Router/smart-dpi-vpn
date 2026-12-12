#!/bin/bash
# premium-failover: восстановить туннель по «лестнице» приложения.
# 
#   1. перезапустить amneziawg (быстрый шанс);
#   2. откат на last-good — единственный шаг без запроса к gateway;
#   3. перевыпустить конфиг текущей страны (peer мог быть отозван);
#   4. следующая страна из избранных (порядок в файле favorites);
#   5. последние успешные из history; иначе сдаться.
#
# Вызывается детектором vpn-smart.sh вместо awg-select next.
set -u
STATE=${PREMIUM_STATE:-/var/lib/amnezia/premium}
SWITCH=/usr/local/sbin/premium-switch.sh
LAST_GOOD=$STATE/last-good.conf
LAST_GOOD_COUNTRY=$STATE/last-good.country
ACTIVE_FILE=$STATE/active_country
FAV=$STATE/favorites
HIST=$STATE/history
log() { logger -t premium-failover "$*" 2>/dev/null || true; echo "$*"; }

wait_health() {
    local hs=0
    for _ in $(seq 1 15); do
        curl -s -o /dev/null -m 4 --interface awg0 "$HEALTH_URL" && return 0
        hs=$(awg show awg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2+0}')
        [ "$hs" != 0 ] && curl -s -o /dev/null -m 4 --interface awg0 "$HEALTH_URL" && return 0
        sleep 1
    done
    return 1
}

restore_last_good() {
    [ -f "$LAST_GOOD" ] || return 1
    log "откат на last-good (без запроса к gateway)"
    install -m 600 -o root -g root "$LAST_GOOD" /etc/amnezia/amneziawg/awg0.conf
    grep -q '^PostUp' /etc/amnezia/amneziawg/awg0.conf || \
        sed -i '/^\[Interface\]/a PostUp = /usr/local/sbin/awg-hook.sh up\nPostDown = /usr/local/sbin/awg-hook.sh down' /etc/amnezia/amneziawg/awg0.conf
    systemctl restart amneziawg 2>/dev/null
    if wait_health; then
        [ -s "$LAST_GOOD_COUNTRY" ] && cp "$LAST_GOOD_COUNTRY" "$ACTIVE_FILE"
        return 0
    fi
    return 1
}

HEALTH_URL=${HEALTH_URL:-https://www.telegram.org/}

if [ -f "$STATE/freeze" ]; then
    log "failover заморожен: $(cat "$STATE/freeze"); пробую только last-good"
    if restore_last_good; then
        log "last-good поднял туннель без запроса к gateway"
        exit 0
    fi
    log "last-good не поднял туннель"
    exit 1
fi
CURRENT=$(cat "$ACTIVE_FILE" 2>/dev/null || true)

log "туннель down — перезапуск amneziawg"
systemctl restart amneziawg 2>/dev/null
if wait_health; then
    log "после рестарта туннель жив"
    exit 0
fi

if restore_last_good; then
    log "last-good поднял туннель"
    exit 0
fi

if [ -n "$CURRENT" ]; then
    log "перевыпускаю конфиг $CURRENT"
    if "$SWITCH" "$CURRENT"; then
        exit 0
    fi
fi

candidates=""
[ -f "$FAV" ] && candidates=$(grep -v '^[[:space:]]*#' "$FAV" | awk 'NF' | tr '\n' ' ')
if [ -f "$HIST" ]; then
    candidates="$candidates $(awk '{print $2}' "$HIST" | tac | awk '!seen[$0]++' | head -n 5 | tr '\n' ' ')"
fi

tries=0
for cc in $candidates; do
    [ "$cc" = "$CURRENT" ] && continue
    [ "$tries" -ge 3 ] && break
    tries=$((tries + 1))
    log "пробую следующую страну: $cc"
    if "$SWITCH" "$cc"; then
        exit 0
    fi
done

log "восстановить туннель не удалось (last-good уже пробовали)"
exit 1





