#!/bin/bash
# awg-update: обновление userspace-AmneziaWG (awg/awg-quick и amneziawg-go).
#
# Запускается с хоста (в т.ч. из панели через nsenter):
#   awg-update.sh install --tools-tag vX --go-tag vY [--tools-sha SHA] [--no-restart]
#
# Что делает: бэкапит текущие бинарники, ставит tools из официального релиза,
# собирает amneziawg-go из исходников (Go 1.25+ скачивается при необходимости),
# перезапускает amneziawg и проверяет handshake. При ошибке — откат.
# Прогресс пишется в /var/lib/zapret2/awg-update.log.
set -u

SCRIPT_TAG=awg-update
LOG=/var/lib/zapret2/awg-update.log
BACKUP_ROOT=/var/backups/smart-dpi-vpn
GO_VERSION=1.25.0
GO_SHA256=2852af0cb20a13139b3448992e69b868e50ed0f8a1e5940ee1de9e19a123b613
TOOLS_REPO=amnezia-vpn/amneziawg-tools
GO_REPO=amnezia-vpn/amneziawg-go
TAG_RE='^v?[0-9]+(\.[0-9]+)+$'
SHA256_RE='^[0-9a-fA-F]{64}$'
NO_RESTART=0
TOOLS_TAG=""
GO_TAG=""
TOOLS_SHA=""
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
if [ -n "${AWG_QUICK_PATCHER:-}" ]; then
    PATCHER="$AWG_QUICK_PATCHER"
elif [ -f "$SCRIPT_DIR/patch-awg-quick.sh" ]; then
    PATCHER="$SCRIPT_DIR/patch-awg-quick.sh"
else
    PATCHER=/usr/local/sbin/patch-awg-quick.sh
fi

while [ $# -gt 0 ]; do
    case "$1" in
        install) : ;;
        check) : ;;
        --tools-tag) TOOLS_TAG=${2:?}; shift ;;
        --go-tag) GO_TAG=${2:?}; shift ;;
        --tools-sha) TOOLS_SHA=${2:-}; shift ;;
        --no-restart) NO_RESTART=1 ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done

log() { echo "$*" | tee -a "$LOG"; logger -t "$SCRIPT_TAG" "$*" 2>/dev/null || true; }

[ "$(id -u)" = 0 ] || { echo "нужен root" >&2; exit 1; }
[ "$(uname -m)" = "x86_64" ] || { echo "поддерживается только x86_64" >&2; exit 1; }
[ -n "$TOOLS_TAG" ] || [ -n "$GO_TAG" ] || { echo "нечего обновлять: нужен --tools-tag и/или --go-tag" >&2; exit 2; }

if [ -n "$TOOLS_TAG" ]; then
    [[ "$TOOLS_TAG" =~ $TAG_RE ]] || { echo "некорректный --tools-tag: $TOOLS_TAG" >&2; exit 2; }
    [ -n "$TOOLS_SHA" ] || { echo "для --tools-tag нужен --tools-sha (sha256 архива)" >&2; exit 2; }
fi
if [ -n "$GO_TAG" ]; then
    [[ "$GO_TAG" =~ $TAG_RE ]] || { echo "некорректный --go-tag: $GO_TAG" >&2; exit 2; }
fi
if [ -n "$TOOLS_SHA" ]; then
    [ -n "$TOOLS_TAG" ] || { echo "--tools-sha задаётся только вместе с --tools-tag" >&2; exit 2; }
    [[ "$TOOLS_SHA" =~ $SHA256_RE ]] || { echo "некорректный --tools-sha (нужно 64 hex)" >&2; exit 2; }
    TOOLS_SHA=$(printf '%s' "$TOOLS_SHA" | tr 'A-F' 'a-f')
fi

mkdir -p "$(dirname "$LOG")" "$BACKUP_ROOT"
: > "$LOG"
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$BACKUP_ROOT/awg-bin-$STAMP"
RESTORE=0

restore() {
    [ "$RESTORE" = 1 ] || return 0
    log "откат: возвращаю бинарники из $BACKUP"
    for b in awg awg-quick amneziawg-go; do
        [ -f "$BACKUP/$b" ] && install -m 0755 "$BACKUP/$b" "/usr/bin/$b"
    done
    systemctl restart amneziawg >/dev/null 2>&1 || true
}

trap 'restore' EXIT

backup_bins() {
    mkdir -p "$BACKUP"
    for b in awg awg-quick amneziawg-go; do
        [ -f "/usr/bin/$b" ] && cp -a "/usr/bin/$b" "$BACKUP/$b"
    done
    log "бэкап бинарников: $BACKUP"
}

patch_quick() {
    [ -f /usr/bin/awg-quick ] || return 0
    [ -f "$PATCHER" ] || { log "tools: нет $PATCHER — путь в awg-quick не проверен"; return 1; }
    local rc=0
    bash "$PATCHER" /usr/bin/awg-quick || rc=$?
    case "$rc" in
        0) return 0 ;;
        2)
            log "tools: ОШИБКА — формат awg-quick изменился, путь конфига не найден; обновление отменено"
            return 1
            ;;
        *) log "tools: не удалось обновить путь в awg-quick (rc=$rc)"; return 1 ;;
    esac
}

install_tools() {
    local tmp url
    url="https://github.com/$TOOLS_REPO/releases/download/$TOOLS_TAG/ubuntu-22.04-amneziawg-tools.zip"
    tmp=$(mktemp -d)
    log "tools: скачиваю $TOOLS_TAG"
    if ! curl -fsSL --proto '=https' --retry 2 --max-time 120 "$url" -o "$tmp/tools.zip"; then
        log "tools: не удалось скачать $url"
        rm -rf "$tmp"
        return 1
    fi
    actual=$(sha256sum "$tmp/tools.zip" | awk '{print $1}')
    if [ "$actual" != "$TOOLS_SHA" ]; then
        log "tools: sha256 не совпал (ждали $TOOLS_SHA, получили $actual)"
        rm -rf "$tmp"
        return 1
    fi
    log "tools: sha256 ок"
    unzip -q "$tmp/tools.zip" -d "$tmp/x" || { log "tools: не распаковался архив"; rm -rf "$tmp"; return 1; }
    local src qsrc
    src=$(find "$tmp/x" -name awg -type f | head -n1)
    qsrc=$(find "$tmp/x" -name awg-quick -type f | head -n1)
    [ -n "$src" ] || { log "tools: в архиве нет awg"; rm -rf "$tmp"; return 1; }
    install -m 0755 "$src" /usr/bin/awg || { rm -rf "$tmp"; return 1; }
    if [ -n "$qsrc" ]; then
        install -m 0755 "$qsrc" /usr/bin/awg-quick
    fi
    if ! patch_quick; then
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$tmp"
    log "tools: установлен $(/usr/bin/awg --version 2>/dev/null | head -n1)"
    return 0
}

ensure_go() {
    if command -v go >/dev/null 2>&1 && [ "$(go version | awk '{print $3}')" ] && \
       printf '%s\n' "$(go version | awk '{print $3}' | sed 's/^go//')" "$GO_VERSION" | sort -V -C; then
        log "go: используется $(go version)"
        return 0
    fi
    log "go: скачиваю go$GO_VERSION (нужен для сборки amneziawg-go)"
    local tmpdir actual
    tmpdir=$(mktemp -d) || return 1
    if ! curl -fsSL --proto '=https' --retry 2 --max-time 300 \
        "https://go.dev/dl/go$GO_VERSION.linux-amd64.tar.gz" -o "$tmpdir/go.tgz"; then
        log "go: не удалось скачать go$GO_VERSION"
        rm -rf "$tmpdir"
        return 1
    fi
    actual=$(sha256sum "$tmpdir/go.tgz" | awk '{print $1}')
    if [ "$actual" != "$GO_SHA256" ]; then
        log "go: sha256 не совпал (ждали $GO_SHA256, получили $actual)"
        rm -rf "$tmpdir"
        return 1
    fi
    rm -rf /usr/local/go
    if ! tar -C /usr/local -xzf "$tmpdir/go.tgz"; then
        log "go: архив не распаковался"
        rm -rf "$tmpdir"
        return 1
    fi
    rm -rf "$tmpdir"
    export PATH="/usr/local/go/bin:$PATH"
    log "go: установлен $(go version)"
    return 0
}

install_go() {
    ensure_go || return 1
    export PATH="/usr/local/go/bin:$PATH"
    export GOTOOLCHAIN=local
    export GOCACHE=/var/cache/awg-go
    export CGO_ENABLED=0
    local tmp dir
    tmp=$(mktemp -d)
    log "go: скачиваю исходники $GO_TAG"
    if ! curl -fsSL --proto '=https' --retry 2 --max-time 180 \
        "https://codeload.github.com/$GO_REPO/tar.gz/refs/tags/$GO_TAG" -o "$tmp/src.tgz"; then
        log "go: не удалось скачать исходники"
        rm -rf "$tmp"
        return 1
    fi
    tar -C "$tmp" -xzf "$tmp/src.tgz" || { log "go: архив не распаковался"; rm -rf "$tmp"; return 1; }
    dir=$(find "$tmp" -maxdepth 1 -type d -name 'amneziawg-go-*' | head -n1)
    [ -n "$dir" ] || { log "go: не найден каталог исходников"; rm -rf "$tmp"; return 1; }
    # Makefile подставляет версию из git describe; без .git делаем это сами.
    # GO_TAG уже проверен по TAG_RE (только цифры и точки, опционально v).
    printf 'package main\n\nconst Version = "%s"\n' "${GO_TAG#v}" > "$dir/version.go"
    log "go: собираю amneziawg-go@$GO_TAG (может занять пару минут)"
    if ! ( cd "$dir" && go build -o "$tmp/amneziawg-go" . ) >>"$LOG" 2>&1; then
        log "go: сборка не удалась (подробности в $LOG)"
        rm -rf "$tmp"
        return 1
    fi
    install -m 0755 "$tmp/amneziawg-go" /usr/bin/amneziawg-go
    rm -rf "$tmp"
    log "go: установлен $(/usr/bin/amneziawg-go --version 2>&1 | head -n1)"
    return 0
}

verify_tunnel() {
    local hs=0
    for _ in $(seq 1 30); do
        hs=$(awg show awg0 latest-handshakes 2>/dev/null | awk 'NR==1{print $2+0}')
        [ "$hs" != 0 ] && break
        sleep 1
    done
    [ "$hs" != 0 ]
}

backup_bins
RESTORE=1
if [ -n "$TOOLS_TAG" ]; then
    install_tools || { exit 1; }
fi
if [ -n "$GO_TAG" ]; then
    install_go || { exit 1; }
fi
patch_quick || { exit 1; }

if [ "$NO_RESTART" = 0 ]; then
    log "перезапускаю amneziawg"
    systemctl restart amneziawg || { log "amneziawg не перезапустился"; exit 1; }
    if ! verify_tunnel; then
        log "handshake не появился за 30 с — откат"
        exit 1
    fi
    log "туннель поднят, handshake есть"
fi

RESTORE=0
log "готово: awg $(/usr/bin/awg --version 2>/dev/null | awk '{print $2}'), amneziawg-go $(/usr/bin/amneziawg-go --version 2>&1 | awk '{print $2}')"
exit 0


