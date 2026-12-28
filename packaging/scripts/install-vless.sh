#!/bin/bash
# install-vless: поставить sing-box (движок VLESS-транспорта) с GitHub.
#
#   install-vless.sh [--ref latest|vX.Y.Z] [--sha256 HEX]
#                    [--dir /opt/sing-box]
#
# Скачивает статический релиз sing-box для linux-amd64/arm64, проверяет,
# что бинарь запускается, и кладёт его в /opt/sing-box/sing-box.
# Скрипты/юнит ставит основной install.sh install — здесь только движок.
#
# sha256 берётся из --sha256 или digest актива в GitHub Releases API
# (файла checksums.txt в новых релизах sing-box нет).
set -u
REF="latest"
DIR=/opt/sing-box
EXPECTED_SHA256=""
SOCKS_PROXY=${UPDATE_PROJECT_SOCKS:-127.0.0.1:10809}
VERSION_RE='^[0-9]+(\.[0-9]+)+$'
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
        --sha256) EXPECTED_SHA256="$2"; shift ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }
case "$REF" in
    latest) ;;
    v*|[0-9]*) ;;
    *) echo "ошибка: --ref должен быть latest или версией vX.Y.Z" >&2; exit 2 ;;
esac
if [ -n "$VERSION" ]; then
    VERSION=${VERSION#v}
fi
if [ -n "$EXPECTED_SHA256" ] \
    && ! printf '%s' "$EXPECTED_SHA256" | grep -qE '^[0-9a-fA-F]{64}$'; then
    echo "ошибка: --sha256 должен быть 64 hex-символа" >&2
    exit 2
fi

TMP=$(mktemp -d /tmp/sing-box-install-XXXXXX)
trap 'rm -rf "$TMP"' EXIT

if [ -z "$VERSION" ]; then
    if [ "$REF" = latest ]; then
        VERSION=$(curl -fsSL --connect-timeout 10 -m 20 \
            https://api.github.com/repos/SagerNet/sing-box/releases/latest \
            | python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"].lstrip("v"))') \
            || { echo "ошибка: не узнал последнюю версию (нет сети?)" >&2; exit 1; }
    else
        VERSION=${REF#v}
    fi
fi
[ -n "$VERSION" ] || { echo "ошибка: пустая версия" >&2; exit 1; }
[[ "$VERSION" =~ $VERSION_RE ]] \
    || { echo "ошибка: некорректная версия sing-box: $VERSION" >&2; exit 1; }
ASSET="sing-box-${VERSION}-linux-${SB_ARCH}.tar.gz"
BASE="https://github.com/SagerNet/sing-box/releases/download/v${VERSION}"
URL="$BASE/$ASSET"
ASSET_URL="$URL"
echo "[*] sing-box v$VERSION ($SB_ARCH)"

# digest актива из GitHub Releases API (надёжнее отсутствующего checksums.txt)
if [ -z "$EXPECTED_SHA256" ]; then
    API_URL="https://api.github.com/repos/SagerNet/sing-box/releases/tags/v${VERSION}"
    if curl -fsSL --connect-timeout 10 -m 30 "$API_URL" -o "$TMP/release.json"; then
        META=$(python3 - "$TMP/release.json" "$ASSET" <<'PY'
import json, sys
path, asset_name = sys.argv[1], sys.argv[2]
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    print("bad json: %s" % exc, file=sys.stderr)
    raise SystemExit(1)
asset = next((a for a in data.get("assets") or []
              if isinstance(a, dict) and a.get("name") == asset_name), None)
if not asset:
    raise SystemExit(1)
digest = str(asset.get("digest") or "").strip().lower()
if digest.startswith("sha256:"):
    digest = digest.split(":", 1)[1]
url = str(asset.get("browser_download_url") or "")
print(digest)
print(url)
PY
) || META=""
        if [ -n "$META" ]; then
            API_SHA=$(printf '%s\n' "$META" | sed -n '1p' | tr 'A-F' 'a-f')
            API_ASSET_URL=$(printf '%s\n' "$META" | sed -n '2p')
            if printf '%s' "$API_SHA" | grep -qE '^[0-9a-f]{64}$'; then
                EXPECTED_SHA256="$API_SHA"
            fi
            if [ -n "$API_ASSET_URL" ]; then
                ASSET_URL="$API_ASSET_URL"
            fi
        fi
    fi
fi
# запасной путь для старых релизов, где ещё публиковался checksums.txt
if [ -z "$EXPECTED_SHA256" ] \
    && curl -fsSL --proto '=https' --connect-timeout 10 -m 60 \
        "$BASE/checksums.txt" -o "$TMP/checksums.txt"; then
    EXPECTED_SHA256=$(awk -v f="$ASSET" \
        '$2 == f || $2 == "*" f {print tolower($1); exit}' "$TMP/checksums.txt")
fi
if ! printf '%s' "$EXPECTED_SHA256" | grep -qE '^[0-9a-fA-F]{64}$'; then
    echo "ошибка: в релизе sing-box v$VERSION нет sha256 для $ASSET" >&2
    exit 1
fi
EXPECTED_SHA256=$(printf '%s' "$EXPECTED_SHA256" | tr 'A-F' 'a-f')

if ! curl -fsSL --proto '=https' --connect-timeout 10 -m 300 \
    "$ASSET_URL" -o "$TMP/sb.tgz"; then
    echo "[*] прямое скачивание не удалось — пробую через socks $SOCKS_PROXY" >&2
    curl -fsSL --proto '=https' --connect-timeout 10 -m 300 \
        --socks5-hostname "$SOCKS_PROXY" "$ASSET_URL" -o "$TMP/sb.tgz" \
        || { echo "ошибка: не скачал $URL" >&2; exit 1; }
fi
actual=$(sha256sum "$TMP/sb.tgz" | awk '{print tolower($1)}')
[ "$actual" = "$EXPECTED_SHA256" ] \
    || { echo "ошибка: sha256 sing-box не совпал (ждали $EXPECTED_SHA256, получили $actual)" >&2; exit 1; }
echo "[*] sha256 ок"
tar -xzf "$TMP/sb.tgz" -C "$TMP" \
    || { echo "ошибка: архив не распаковался" >&2; exit 1; }

BIN=$(find "$TMP" -maxdepth 2 -name sing-box -type f | head -1)
[ -n "$BIN" ] || { echo "ошибка: в архиве нет sing-box" >&2; exit 1; }
[ -x "$BIN" ] || chmod +x "$BIN"
mkdir -p "$DIR" || exit 1
TMP_TARGET="$DIR/.sing-box.new.$$"
install -m 0755 "$BIN" "$TMP_TARGET" || { rm -f "$TMP_TARGET"; exit 1; }
# атомарная замена: не перезаписываем исполняемый файл работающего сервиса
mv -f "$TMP_TARGET" "$DIR/sing-box" || { rm -f "$TMP_TARGET"; exit 1; }
[ -x "$DIR/sing-box" ] || { echo "ошибка: бинарь не установлен" >&2; exit 1; }

if "$DIR/sing-box" version >/dev/null 2>&1; then
    echo "[*] установлен: $("$DIR/sing-box" version | head -1)"
else
    echo "ошибка: бинарь не запускается на этой системе" >&2
    exit 1
fi
echo "$VERSION" > "$DIR/VERSION"
exit 0
