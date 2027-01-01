#!/bin/bash
# install-amneziawg: awg, awg-quick, amneziawg-go.
# Ставит userspace-реализацию AmneziaWG (ядро не требуется).
#
# Порядок источников:
#   1) уже установлено — выходим;
#   2) bundled packaging/bin (amd64) — копируем;
#   3) amd64: релиз amneziawg-tools с GitHub; иначе — сборка из исходников;
#   4) amneziawg-go: bundled или сборка из исходников (нужен Go).
#
#   sudo packaging/scripts/install-amneziawg.sh [--yes] [--from-source]
set -u
YES=0
FROM_SOURCE=0
TOOLS_TAG=${TOOLS_TAG:-v3.1.20260812}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
BUNDLED=$(cd "$SCRIPT_DIR/../bin" 2>/dev/null && pwd)

while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y) YES=1 ;;
        --from-source) FROM_SOURCE=1 ;;
        --tools-tag) TOOLS_TAG="$2"; shift ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1"; exit 1 ;;
    esac
    shift
done

[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }
ARCH=$(uname -m)
echo "архитектура: $ARCH"

need_tools=0
need_go=0
[ -x /usr/bin/awg ] && /usr/bin/awg --version >/dev/null 2>&1 || need_tools=1
[ -x /usr/bin/awg-quick ] || need_tools=1
command -v amneziawg-go >/dev/null 2>&1 || need_go=1

patch_awg_quick() {
    [ -f /usr/bin/awg-quick ] || return 0
    local rc=0
    bash "$SCRIPT_DIR/patch-awg-quick.sh" /usr/bin/awg-quick || rc=$?
    case "$rc" in
        0) return 0 ;;
        2)
            echo "ВНИМАНИЕ: в /usr/bin/awg-quick не найден ожидаемый путь /etc/amnezia/amneziawg/ — проверьте вручную" >&2
            return 0
            ;;
        *) echo "не удалось обновить путь в awg-quick" >&2; return 1 ;;
    esac
}

if [ "$need_tools" = 0 ] && [ "$need_go" = 0 ]; then
    echo "AmneziaWG уже установлен:"
    awg --version 2>/dev/null | head -n1
    command -v amneziawg-go
    patch_awg_quick || exit 1
    exit 0
fi

if [ "$YES" != 1 ]; then
    echo "Будет установлено: awg/awg-quick/amneziawg-go (tools: $TOOLS_TAG)."
    read -r -p "Продолжить? [y/N] " a
    case "$a" in y|Y|yes|да|д) ;; *) echo "отменено"; exit 1 ;; esac
fi

command -v apt-get >/dev/null || { echo "поддерживаются только Debian/Ubuntu"; exit 1; }
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl unzip

install_bundled() {
    local name=$1 dst=$2
    [ -n "$BUNDLED" ] && [ -f "$BUNDLED/$name" ] || return 1
    install -m 0755 "$BUNDLED/$name" "$dst"
    return 0
}

if [ "$ARCH" = "x86_64" ] && [ "$FROM_SOURCE" = 0 ]; then
    # --- готовые бинарники --------------------------------------------------
    if [ "$need_tools" = 1 ]; then
        if install_bundled awg /usr/bin/awg && install_bundled awg-quick /usr/bin/awg-quick; then
            echo "awg/awg-quick: взяты из packaging/bin"
            need_tools=0
        else
            echo "в бандле нет tools — качаем релиз $TOOLS_TAG"
            tmp=$(mktemp -d)
            url="https://github.com/amnezia-vpn/amneziawg-tools/releases/download/$TOOLS_TAG/ubuntu-22.04-amneziawg-tools.zip"
            if curl -fsSL "$url" -o "$tmp/tools.zip"; then
                unzip -q "$tmp/tools.zip" -d "$tmp"
                src=$(find "$tmp" -name awg -type f | head -n1)
                qsrc=$(find "$tmp" -name awg-quick -type f | head -n1)
                [ -n "$src" ] && install -m 0755 "$src" /usr/bin/awg
                [ -n "$qsrc" ] && install -m 0755 "$qsrc" /usr/bin/awg-quick
                need_tools=0
            else
                echo "не удалось скачать $url — переходим к сборке"
            fi
            rm -rf "$tmp"
        fi
    fi
    if [ "$need_go" = 1 ] && install_bundled amneziawg-go /usr/bin/amneziawg-go; then
        echo "amneziawg-go: взят из packaging/bin"
        need_go=0
    fi
fi

# --- сборка из исходников ---------------------------------------------------
if [ "$need_tools" = 1 ] || [ "$need_go" = 1 ] || [ "$FROM_SOURCE" = 1 ]; then
    apt-get install -y --no-install-recommends git make gcc libc6-dev
fi

if [ "$need_tools" = 1 ] || [ "$FROM_SOURCE" = 1 ]; then
    echo "собираем amneziawg-tools…"
    tmp=$(mktemp -d)
    git clone --depth 1 https://github.com/amnezia-vpn/amneziawg-tools "$tmp/tools" || {
        echo "git clone amneziawg-tools не удался"; exit 1; }
    ( cd "$tmp/tools/src" && make && make install ) || {
        echo "сборка amneziawg-tools не удалась (нужны make/gcc)"; exit 1; }
    rm -rf "$tmp"
fi

if [ "$need_go" = 1 ] || [ "$FROM_SOURCE" = 1 ]; then
    echo "собираем amneziawg-go…"
    command -v go >/dev/null 2>&1 || apt-get install -y --no-install-recommends golang-go
    command -v go >/dev/null 2>&1 || { echo "нет Go — установите golang-go и повторите"; exit 1; }
    tmp=$(mktemp -d)
    git clone --depth 1 https://github.com/amnezia-vpn/amneziawg-go "$tmp/go" || {
        echo "git clone amneziawg-go не удался"; exit 1; }
    ( cd "$tmp/go" && CGO_ENABLED=0 make && install -m 0755 amneziawg-go /usr/bin/amneziawg-go ) || {
        echo "сборка amneziawg-go не удалась"; exit 1; }
    rm -rf "$tmp"
fi

patch_awg_quick || exit 1

echo
echo "готово:"
awg --version 2>/dev/null | head -n1 || echo "awg: нет"
command -v awg-quick >/dev/null && echo "awg-quick: $(command -v awg-quick)"
command -v amneziawg-go >/dev/null && echo "amneziawg-go: $(command -v amneziawg-go)"
[ -c /dev/net/tun ] || echo "ВНИМАНИЕ: нет /dev/net/tun — туннель не поднимется"
