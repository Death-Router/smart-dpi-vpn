#!/bin/bash
# preflight: проверка готовности машины к smart-dpi-vpn.
# Ничего не меняет. Код возврата 0 — критичных проблем нет, 1 — есть.
#
# Использование:
#   sudo packaging/scripts/preflight.sh          # человекочитаемо
#   sudo packaging/scripts/preflight.sh --json   # машинно
set -u

JSON=0
[ "${1:-}" = "--json" ] && JSON=1

pass=0; miss=0; warn=0
declare -a misses=() warns=()

ok()   { pass=$((pass+1)); [ "$JSON" = 1 ] || printf '\033[1;32mPASS\033[0m %s\n' "$1"; }
no()   { miss=$((miss+1)); misses+=("$1"); [ "$JSON" = 1 ] || printf '\033[1;31mMISS\033[0m %s\n' "$1"; }
soft() { warn=$((warn+1)); warns+=("$1"); [ "$JSON" = 1 ] || printf '\033[1;33mWARN\033[0m %s\n' "$1"; }

has_cmd() { command -v "$1" >/dev/null 2>&1; }
has_pkg() { dpkg -s "$1" >/dev/null 2>&1; }
unit_exists() { systemctl list-unit-files 2>/dev/null | grep -q "^$1"; }

# --- база -------------------------------------------------------------------
[ "$(id -u)" = 0 ] && ok "root" || no "root (запустите через sudo)"
if [ -r /etc/os-release ]; then
    . /etc/os-release
    case "${ID:-}" in
        ubuntu|debian) ok "ОС: ${PRETTY_NAME:-$ID}" ;;
        *) soft "ОС: ${PRETTY_NAME:-$ID} — поддерживаются Ubuntu/Debian" ;;
    esac
else
    soft "не удалось определить ОС"
fi
has_cmd apt-get && ok "apt-get" || no "apt-get (нужен Debian/Ubuntu)"
[ -d /run/systemd/system ] && ok "systemd" || no "systemd (PID 1)"
[ -c /dev/net/tun ] && ok "/dev/net/tun (для туннеля)" || no "/dev/net/tun"

# --- пакеты для роутерной части ---------------------------------------------
for spec in "nftables:nft" "conntrack:conntrack" "curl:curl" "dnsutils:dig" \
            "iptables:iptables" "dnsmasq:dnsmasq"; do
    pkg=${spec%%:*}; bin=${spec##*:}
    if has_cmd "$bin"; then ok "пакет $pkg ($bin)"; else no "пакет $pkg ($bin)"; fi
done
has_cmd resolvectl && ok "systemd-resolved (resolvectl)" || no "systemd-resolved (resolvectl)"

# --- zapret2 -----------------------------------------------------------------
if [ -x /opt/zapret2/nfq2/nfqws2 ]; then
    ok "zapret2 (движок nfqws2)"
else
    no "zapret2 (/opt/zapret2) — поставьте: packaging/scripts/install-zapret2.sh"
fi
if unit_exists zapret2.service; then ok "юнит zapret2.service"; else no "юнит zapret2.service"; fi

# --- AmneziaWG ---------------------------------------------------------------
for b in awg awg-quick amneziawg-go; do
    if has_cmd "$b"; then ok "бинарник $b"; else no "бинарник $b — поставьте: packaging/scripts/install-amneziawg.sh"; fi
done

# --- панель ------------------------------------------------------------------
if has_cmd docker; then
    ok "docker"
    if docker compose version >/dev/null 2>&1; then ok "docker compose v2"; else no "docker compose v2"; fi
else
    no "docker (для панели) — поставьте: packaging/scripts/install-docker.sh"
fi

# --- сеть --------------------------------------------------------------------
WAN_IF=$(ip route show default 2>/dev/null | head -n1 | grep -oE "dev [a-z0-9@.]+" | awk '{print $2}')
if [ -n "${WAN_IF:-}" ]; then ok "WAN-интерфейс: $WAN_IF"; else no "интерфейс по умолчанию (нет default-маршрута)"; fi

# --- итог --------------------------------------------------------------------
if [ "$JSON" = 1 ]; then
    printf '{"pass":%d,"miss":%d,"warn":%d,"missing":[' "$pass" "$miss" "$warn"
    first=1
    for m in "${misses[@]:-}"; do [ -n "$m" ] || continue; [ $first = 1 ] || printf ','; printf '"%s"' "$m"; first=0; done
    printf '],"warnings":['
    first=1
    for w in "${warns[@]:-}"; do [ -n "$w" ] || continue; [ $first = 1 ] || printf ','; printf '"%s"' "$w"; first=0; done
    printf ']}\n'
else
    echo "———"
    echo "PASS=$pass MISS=$miss WARN=$warn"
    if [ "$miss" -gt 0 ]; then
        echo
        echo "Что делать:"
        echo "  1) базовые пакеты:      sudo packaging/scripts/install-deps.sh"
        echo "  2) zapret2 (дурение):   sudo packaging/scripts/install-zapret2.sh"
        echo "     AmneziaWG:           sudo packaging/scripts/install-amneziawg.sh"
        echo "  3) Docker (панель):     sudo packaging/scripts/install-docker.sh"
        echo "  4) затем:               sudo packaging/install.sh install"
        echo "  Подробно: docs/INSTALL.md"
    fi
fi

[ "$miss" -eq 0 ]
