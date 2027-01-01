#!/bin/bash
# awg-prestart: вызывается из systemd ПЕРЕД awg-quick up.
# Добавляет endpoint (и текущий IP endpoint'а из конфига awg0) в исключения
# zapret2 (nozapret) ДО того, как awg-quick применит конфиг и начнёт
# хендшейк. Иначе первые пакеты хендшейка попадают в NFQUEUE и дурятся —
# туннель может не подняться (гонка PostUp-хука против хендшейка).
set -u
CONF=/etc/smart-dpi-vpn/awg/awg0.conf
mkdir -p /var/lib/smart-dpi-vpn
EP_CACHE=/var/lib/smart-dpi-vpn/endpoint

nft list table inet zapret2 >/dev/null 2>&1 || exit 0   # zapret2 не поднят — нечего исключать

host=$(awk '$1=="Endpoint"{print $3}' "$CONF" 2>/dev/null | cut -d: -f1 | tr -d '[]')
[ -n "$host" ] || exit 0

if [[ $host =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    ip="$host"
else
    ip=$(getent ahostsv4 "$host" 2>/dev/null | awk '{print $1; exit}')
fi
[ -n "$ip" ] || exit 0

echo "$ip" > "$EP_CACHE"
chmod 640 "$EP_CACHE" 2>/dev/null || true
nft list set inet zapret2 nozapret 2>/dev/null | grep -q "$ip" || \
    nft add element inet zapret2 nozapret { $ip }
exit 0
