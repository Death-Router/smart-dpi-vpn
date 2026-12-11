#!/bin/bash
# premium-refresh: обновить конфиги Amnezia Premium из gateway (без приложения).
#
# Для каждой пары «страна → installation_uuid» из /etc/amnezia/premium/slots:
#   1. запрашивает свежий конфиг (premium_fetch.py fetch --slot);
#   2. проверяет handshake/выход на временном awgtest (production не трогает);
#   3. живой конфиг ставит в servers/<cc>.conf, мёртвый — не трогает старый.
# Активный сервер пропускается: его peer нельзя перевыпускать на ходу.
set -u
KEY=${PREMIUM_KEY:-/etc/amnezia/premium/activation.key}
SLOTS=${PREMIUM_SLOTS:-/etc/amnezia/premium/slots}
FETCH=${PREMIUM_FETCH:-/usr/local/sbin/premium_fetch.py}
SRV=/etc/amnezia/amneziawg/servers
IF=awgtest
ACTIVE=$(cat /var/lib/amnezia/active_server 2>/dev/null)

log() { logger -t premium-refresh "$*" 2>/dev/null || true; echo "$*"; }

cleanup_iface() {
    ip route del 1.1.1.1/32 dev "$IF" 2>/dev/null
    awg-quick down "$IF" >/dev/null 2>&1
    ip link del "$IF" 2>/dev/null
    rm -f "/etc/amnezia/amneziawg/$IF.conf"
}

# handshake + выход через туннель; 0 — живой
test_conf() {
    local conf=$1 hs=0
    cleanup_iface
    cp "$conf" "/etc/amnezia/amneziawg/$IF.conf"
    sed -i '/^PostUp/d;/^PostDown/d' "/etc/amnezia/amneziawg/$IF.conf"
    chmod 600 "/etc/amnezia/amneziawg/$IF.conf"
    if ! awg-quick up "$IF" >/tmp/premium-test.log 2>&1; then
        cleanup_iface
        return 1
    fi
    ip route replace 1.1.1.1/32 dev "$IF"
    for _ in $(seq 1 20); do
        ping -c 1 -W 1 1.1.1.1 >/dev/null 2>&1
        hs=$(awg show "$IF" latest-handshakes | awk 'NR==1{print $2+0}')
        [ "$hs" != 0 ] && break
        sleep 1
    done
    cleanup_iface
    [ "$hs" != 0 ]
}

[ -f "$KEY" ] || { log "нет $KEY"; exit 1; }
[ -f "$SLOTS" ] || { log "нет $SLOTS"; exit 1; }

rc=0
while read -r cc slot rest; do
    case "${cc:-}" in ''|'#'*) continue ;; esac
    if [ "$cc" = "$ACTIVE" ]; then
        log "$cc: активный сервер — пропуск (перевыпуск peer на ходу порвёт туннель)"
        continue
    fi
    tmp=$(mktemp /tmp/premium-XXXXXX.conf)
    if ! python3 "$FETCH" --key "$KEY" fetch "$cc" --slot "$slot" --out "$tmp" >>/tmp/premium-fetch.log 2>&1; then
        log "$cc: gateway не выдал конфиг (подробности в /tmp/premium-fetch.log)"
        rm -f "$tmp"
        rc=1
        continue
    fi
    if test_conf "$tmp"; then
        if [ -f "$SRV/$cc.conf" ]; then
            cp -a "$SRV/$cc.conf" "/var/backups/amnezia-split/$cc.conf.$(date +%Y%m%d-%H%M%S)"
        fi
        install -m 600 -o root -g root "$tmp" "$SRV/$cc.conf"
        /usr/local/sbin/awg-select.sh ok "$cc" >/dev/null 2>&1
        log "$cc: конфиг обновлён, handshake есть"
    else
        log "$cc: конфиг получен, но handshake нет — старый оставлен"
        rc=1
    fi
    rm -f "$tmp"
done < "$SLOTS"
exit $rc
