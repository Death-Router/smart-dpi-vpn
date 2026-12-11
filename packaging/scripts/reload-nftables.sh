#!/bin/bash
# reload-nftables: применить /etc/nftables.conf и вернуть runtime-правила.
#
# Подменяет ExecReload у nftables.service: обычный `systemctl reload nftables`
# выполняет только `nft -f`, из-за чего правила LAN↔awg0 в основной FORWARD
# исчезают (их добавляет ensure-main-forward, а ExecStartPost при reload не
# вызывается). Здесь после применения конфига правила возвращаются.
set -u
CONF=${AWG_NFTABLES_CONF:-/etc/nftables.conf}

if ! nft -f "$CONF"; then
    echo "reload-nftables: nft -f $CONF завершился с ошибкой" >&2
    exit 1
fi

if [ -x /usr/local/sbin/ensure-main-forward.sh ]; then
    /usr/local/sbin/ensure-main-forward.sh || true
fi
exit 0
