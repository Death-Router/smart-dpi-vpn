#!/bin/bash
# install-vless: поставить sing-box (движок VLESS-транспорта) с GitHub.
#
#   install-vless.sh [--ref latest|vX.Y.Z] [--dir /opt/sing-box]
#
# Скачивает статический релиз sing-box для linux-amd64, проверяет, что бинарь
# запускается, и кладёт его в /opt/sing-box/sing-box. Скрипты/юнит ставит
# основной install.sh install — здесь только движок.
set -u
REF="latest"
DIR=/opt/sing-box
ARCH=$(uname -m)
case "$ARCH" in
    x86_64|amd64) SB_ARCH=amd64 ;;
    aarch64|arm64) SB_ARCH=arm64 ;;
    *) echo "ошибка: неподдерживаемая архитектура $ARCH" >&2; exit 2 ;;
esac

VERSION=${VLESS_SINGBOX_VERSION:-}
while [ $# -gt 0 ]; do
    case "$1" in
        --ref) REF="$2"; shift ;;
        --dir) DIR="$2"; shift ;;
        -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }

TMP=$(mktemp -d /tmp/sing-box-install-XXXXXX)
trap 'rm -rf "$TMP"' EXIT

if [ -z "$VERSION" ]; then
    if [ "$REF" = latest ]; then
        VERSION=$(curl -s -m 20 https://api.github.com/repos/SagerNet/sing-box/releases/latest \
            | python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"].lstrip("v"))') \
            || { echo "ошибка: не узнал последнюю версию (нет сети?)" >&2; exit 1; }
    else
        VERSION=${REF#v}
    fi
fi
[ -n "$VERSION" ] || { echo "ошибка: пустая версия" >&2; exit 1; }
URL="https://github.com/SagerNet/sing-box/releases/download/v${VERSION}/sing-box-${VERSION}-linux-${SB_ARCH}.tar.gz"
echo "[*] sing-box v$VERSION ($SB_ARCH)"

curl -fsSL -m 300 "$URL" -o "$TMP/sb.tgz" \
    || { echo "ошибка: не скачал $URL" >&2; exit 1; }
tar -xzf "$TMP/sb.tgz" -C "$TMP" \
    || { echo "ошибка: архив не распаковался" >&2; exit 1; }

find "$TMP" -maxdepth 2 -name sing-box -type f | head -1 | while read -r bin; do
    [ -x "$bin" ] || chmod +x "$bin"
    mkdir -p "$DIR"
    install -m 0755 "$bin" "$DIR/sing-box" || exit 1
done
[ -x "$DIR/sing-box" ] || { echo "ошибка: бинарь не установлен" >&2; exit 1; }

if "$DIR/sing-box" version >/dev/null 2>&1; then
    echo "[*] установлен: $("$DIR/sing-box" version | head -1)"
else
    echo "ошибка: бинарь не запускается на этой системе" >&2
    exit 1
fi
echo "$VERSION" > "$DIR/VERSION"
exit 0
