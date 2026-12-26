#!/bin/bash
# install-smartdns: поставить статический SmartDNS (Release48.5) для DNS-движка.
#
#   install-smartdns.sh [--file /path/to/smartdns] [--dir /opt/smartdns]
#
# Без --file скачивает smartdns-x86_64 с GitHub (при блокировке — через
# VLESS socks 127.0.0.1:10809), проверяет sha256 и кладёт в /opt/smartdns.
# Release48.5 поддерживает UDP/TCP/DoT/DoH/DoQ/DoH3 (в apt-сборке 46.1 нет
# DoQ/DoH3), бинарник статический и не тянет зависимостей.
set -u
DIR=/opt/smartdns
LOCAL_FILE=""
RELEASE="Release48.5"
ASSET="smartdns-x86_64"
EXPECTED_SHA256="a12dc36b7e1f32cfc46e003ab559ee4957a5a4b01b735ce552ad297690eeb2b9"
URL="https://github.com/pymumu/smartdns/releases/download/${RELEASE}/${ASSET}"
SOCKS_PROXY=${UPDATE_PROJECT_SOCKS:-127.0.0.1:10809}

while [ $# -gt 0 ]; do
    case "$1" in
        --file) LOCAL_FILE="${2:-}"; shift ;;
        --dir) DIR="${2:-}"; shift ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }
case "$(uname -m)" in
    x86_64|amd64) ;;
    *) echo "ошибка: поддерживается только x86_64 (сейчас $(uname -m))" >&2; exit 2 ;;
esac

TMP=$(mktemp -d /tmp/smartdns-install-XXXXXX)
trap 'rm -rf "$TMP"' EXIT
BIN="$TMP/$ASSET"
if [ -n "$LOCAL_FILE" ]; then
    [ -f "$LOCAL_FILE" ] || { echo "ошибка: нет файла $LOCAL_FILE" >&2; exit 1; }
    cp -- "$LOCAL_FILE" "$BIN" || exit 1
else
    echo "[*] SmartDNS $RELEASE ($ASSET)"
    CURL_OPTS=(-fsSL --proto '=https' --connect-timeout 10 --max-time 300)
    if ! curl "${CURL_OPTS[@]}" "$URL" -o "$BIN"; then
        echo "[*] прямое скачивание не удалось — пробую через socks $SOCKS_PROXY"
        curl "${CURL_OPTS[@]}" --socks5-hostname "$SOCKS_PROXY" "$URL" -o "$BIN" \
            || { echo "ошибка: не скачал $URL" >&2; exit 1; }
    fi
fi
actual=$(sha256sum "$BIN" | awk '{print tolower($1)}')
if [ "$actual" != "$EXPECTED_SHA256" ]; then
    echo "ошибка: sha256 SmartDNS не совпал (ждали $EXPECTED_SHA256, получили $actual)" >&2
    exit 1
fi
echo "[*] sha256 ок"
mkdir -p "$DIR" || exit 1
install -m 0755 "$BIN" "$DIR/smartdns" || exit 1
if "$DIR/smartdns" -v >/dev/null 2>&1; then
    echo "[*] установлен: $("$DIR/smartdns" -v | head -1)"
else
    echo "ошибка: SmartDNS не запускается на этой системе" >&2
    exit 1
fi
printf '%s\n' "$RELEASE" > "$DIR/VERSION"
exit 0
