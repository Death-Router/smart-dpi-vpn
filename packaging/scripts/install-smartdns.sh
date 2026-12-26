#!/bin/bash
# install-smartdns: поставить статический SmartDNS для DNS-движка панели.
#
#   install-smartdns.sh [--ref latest|ReleaseXX] [--sha256 HEX]
#                       [--file /path/to/smartdns] [--dir /opt/smartdns]
#
# Без --file скачивает smartdns-x86_64 с GitHub (при блокировке — через
# VLESS socks 127.0.0.1:10809), сверяет sha256 с digest из GitHub Releases
# API (или --sha256) и кладёт в /opt/smartdns. Release48.5+ поддерживает
# UDP/TCP/DoT/DoH/DoQ/DoH3 (в apt-сборке 46.1 нет DoQ/DoH3).
set -u
DIR=/opt/smartdns
LOCAL_FILE=""
REF="Release48.5"
EXPECTED_SHA256=""
ASSET="smartdns-x86_64"
# Проверенный digest Release48.5 — запасной вариант для --file / старого API.
PINNED_RELEASE="Release48.5"
PINNED_SHA256="a12dc36b7e1f32cfc46e003ab559ee4957a5a4b01b735ce552ad297690eeb2b9"
GITHUB_API="https://api.github.com/repos/pymumu/smartdns/releases"
SOCKS_PROXY=${UPDATE_PROJECT_SOCKS:-127.0.0.1:10809}

while [ $# -gt 0 ]; do
    case "$1" in
        --file) LOCAL_FILE="${2:-}"; shift ;;
        --dir) DIR="${2:-}"; shift ;;
        --ref) REF="${2:-}"; shift ;;
        --sha256) EXPECTED_SHA256="${2:-}"; shift ;;
        -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$(id -u)" = 0 ] || { echo "ошибка: нужен root" >&2; exit 1; }
case "$(uname -m)" in
    x86_64|amd64) ;;
    *) echo "ошибка: поддерживается только x86_64 (сейчас $(uname -m))" >&2; exit 2 ;;
esac
case "$REF" in
    latest) ;;
    [A-Za-z0-9._-]*) ;;
    *) echo "ошибка: некорректный --ref: $REF" >&2; exit 2 ;;
esac
if [ -n "$EXPECTED_SHA256" ] && ! printf '%s' "$EXPECTED_SHA256" | grep -qE '^[0-9a-fA-F]{64}$'; then
    echo "ошибка: --sha256 должен быть 64 hex-символа" >&2
    exit 2
fi

TMP=$(mktemp -d /tmp/smartdns-install-XXXXXX)
trap 'rm -rf "$TMP"' EXIT
BIN="$TMP/$ASSET"

fetch_url() {
    local url="$1" out="$2"
    if curl -fsSL --proto '=https' --connect-timeout 10 --max-time 60 "$url" -o "$out"; then
        return 0
    fi
    echo "[*] прямое обращение не удалось — пробую через socks $SOCKS_PROXY" >&2
    curl -fsSL --proto '=https' --connect-timeout 10 --max-time 60 \
        --socks5-hostname "$SOCKS_PROXY" "$url" -o "$out"
}

if [ -n "$LOCAL_FILE" ]; then
    [ -f "$LOCAL_FILE" ] || { echo "ошибка: нет файла $LOCAL_FILE" >&2; exit 1; }
    cp -- "$LOCAL_FILE" "$BIN" || exit 1
    if [ -z "$EXPECTED_SHA256" ] && [ "$REF" = "$PINNED_RELEASE" ]; then
        EXPECTED_SHA256="$PINNED_SHA256"
    fi
    if [ -z "$EXPECTED_SHA256" ]; then
        echo "ошибка: для --file с --ref $REF укажите --sha256" >&2
        exit 1
    fi
    TAG="$REF"
else
    echo "[*] SmartDNS $REF ($ASSET)"
    if [ "$REF" = "latest" ]; then
        API_URL="$GITHUB_API/latest"
    else
        API_URL="$GITHUB_API/tags/$REF"
    fi
    fetch_url "$API_URL" "$TMP/release.json" \
        || { echo "ошибка: GitHub API недоступен ($API_URL)" >&2; exit 1; }
    META=$(python3 - "$TMP/release.json" "$ASSET" <<'PY'
import json, sys
path, asset_name = sys.argv[1], sys.argv[2]
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    print("bad json: %s" % exc, file=sys.stderr)
    raise SystemExit(1)
tag = str(data.get("tag_name") or "").strip()
asset = next((a for a in data.get("assets") or []
              if isinstance(a, dict) and a.get("name") == asset_name), None)
if not tag or not asset:
    print("в релизе нет %s" % asset_name, file=sys.stderr)
    raise SystemExit(1)
digest = str(asset.get("digest") or "").strip()
if digest.lower().startswith("sha256:"):
    digest = digest.split(":", 1)[1]
url = str(asset.get("browser_download_url") or "")
print(tag)
print(digest)
print(url)
PY
    ) || { echo "ошибка: не разобрал ответ GitHub API" >&2; exit 1; }
    TAG=$(printf '%s\n' "$META" | sed -n '1p')
    API_SHA=$(printf '%s\n' "$META" | sed -n '2p' | tr 'A-F' 'a-f')
    ASSET_URL=$(printf '%s\n' "$META" | sed -n '3p')
    if [ -z "$EXPECTED_SHA256" ]; then
        EXPECTED_SHA256="$API_SHA"
    fi
    if [ -z "$EXPECTED_SHA256" ] && [ "$TAG" = "$PINNED_RELEASE" ]; then
        EXPECTED_SHA256="$PINNED_SHA256"
    fi
    if ! printf '%s' "$EXPECTED_SHA256" | grep -qE '^[0-9a-fA-F]{64}$'; then
        echo "ошибка: в релизе $TAG нет sha256 digest для $ASSET" >&2
        exit 1
    fi
    if [ -z "$ASSET_URL" ]; then
        ASSET_URL="https://github.com/pymumu/smartdns/releases/download/$TAG/$ASSET"
    fi
    fetch_url "$ASSET_URL" "$BIN" \
        || { echo "ошибка: не скачал $ASSET_URL" >&2; exit 1; }
fi
actual=$(sha256sum "$BIN" | awk '{print tolower($1)}')
expected_lc=$(printf '%s' "$EXPECTED_SHA256" | tr 'A-F' 'a-f')
if [ "$actual" != "$expected_lc" ]; then
    echo "ошибка: sha256 SmartDNS не совпал (ждали $expected_lc, получили $actual)" >&2
    exit 1
fi
echo "[*] sha256 ок"
mkdir -p "$DIR" || exit 1
TARGET="$DIR/smartdns"
TMP_TARGET="$DIR/.smartdns.new.$$"
install -m 0755 "$BIN" "$TMP_TARGET" || { rm -f "$TMP_TARGET"; exit 1; }
# Атомарная замена: на Linux не перезаписывает исполняемый файл работающего
# сервиса на месте (иначе возможен ETXTBSY); старый inode остаётся у процесса.
mv -f "$TMP_TARGET" "$TARGET" || { rm -f "$TMP_TARGET"; exit 1; }
if "$TARGET" -v >/dev/null 2>&1; then
    echo "[*] установлен: $("$TARGET" -v | head -1)"
else
    echo "ошибка: SmartDNS не запускается на этой системе" >&2
    exit 1
fi
printf '%s\n' "$TAG" > "$DIR/VERSION"
exit 0
