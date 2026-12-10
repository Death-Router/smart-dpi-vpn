#!/bin/bash
# install-deps: базовые пакеты для роутерной части smart-dpi-vpn.
# Идемпотентно: ставит только отсутствующее.
#
#   sudo packaging/scripts/install-deps.sh [--yes]
set -u
YES=0
[ "${1:-}" = "--yes" ] && YES=1
[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }
command -v apt-get >/dev/null || { echo "поддерживаются только Debian/Ubuntu (apt)"; exit 1; }

PKGS="nftables conntrack curl dnsutils iptables dnsmasq systemd-resolved ca-certificates"
missing=""
for p in $PKGS; do
    dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"
done

if [ -z "$missing" ]; then
    echo "все базовые пакеты уже установлены"
    exit 0
fi
echo "не хватает:$missing"
if [ "$YES" != 1 ]; then
    read -r -p "Установить? [y/N] " a
    case "$a" in y|Y|yes|да|д) ;; *) echo "отменено"; exit 1 ;; esac
fi

apt-get update
# systemd-resolved в некоторых сборках уже часть systemd
for p in $missing; do
    apt-get install -y --no-install-recommends "$p" || echo "предупреждение: $p не установился"
done
echo "готово. Проверка: sudo packaging/scripts/preflight.sh"
