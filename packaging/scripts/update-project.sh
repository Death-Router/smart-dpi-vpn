#!/bin/bash
# update-project: обновить исходники проекта с GitHub и переустановить.
#
# Запускается панелью через `systemd-run` (отдельный юнит), потому что
# пересборка панели перезапускает контейнер, из которого пришёл запрос.
# Лог: /var/log/smart-dpi-project-update.log
#
#   update-project.sh [--sha <hash>] [--ref main] [--dir /opt/smart-dpi-vpn.src]
#                     [--image-tar <file>] [--skip-panel]
#                     [--source-tar <file>]
#
#   --source-tar <file> локальный архив исходников (формат GitHub tar.gz) — без сети
#   --image-tar <file>  готовая панель (docker save tar) вместо сборки на роутере
#   --skip-panel        только роутерная часть, панель не трогать
#
# Настройки сборки (PIP_INDEX_URL, APT_MIRROR, HTTPS_PROXY и т.п.) читаются из
# /etc/default/smart-dpi-update (или $UPDATE_PROJECT_ENV), если файл существует.
set -u
SHA=""
REF="main"
DIR=/opt/smart-dpi-vpn.src
IMAGE_TAR=""
SKIP_PANEL=0
SOURCE_TAR=""
LOG=/var/log/smart-dpi-project-update.log

while [ $# -gt 0 ]; do
    case "$1" in
        --sha) SHA="${2:-}"; shift ;;
        --ref) REF="${2:-main}"; shift ;;
        --dir) DIR="${2:-}"; shift ;;
        --image-tar) IMAGE_TAR="${2:-}"; shift ;;
        --source-tar) SOURCE_TAR="${2:-}"; shift ;;
        --skip-panel) SKIP_PANEL=1 ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done

mkdir -p "$(dirname "$LOG")"
: > "$LOG"
exec >>"$LOG" 2>&1
log() { echo "$(date '+%F %T') $*"; }

# Зеркала/прокси для сборки панели. Панельный systemd-run не передаёт окружение
# вызывающего процесса, поэтому настройки берём из root-only конфига. `set -a`
# нужен, чтобы install-panel.sh -> docker build унаследовали эти переменные.
PROJECT_ENV=${UPDATE_PROJECT_ENV:-/etc/default/smart-dpi-update}
if [ -r "$PROJECT_ENV" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$PROJECT_ENV"
    set +a
    log "настройки сборки загружены из $PROJECT_ENV"
fi

# Панель ставит project_update=true перед запуском скрипта. Новая панель
# сбросит флаг сама при старте; при ошибке (панель не перезапустилась)
# сбрасываем здесь, иначе окно «Обновления» будет висеть.
clear_project_update() {
    local f=${UPGRADES_STATE:-/var/lib/zapret2/upgrades.json}
    [ -f "$f" ] || return 0
    python3 - "$f" <<'PY' || true
import datetime, json, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
except Exception:
    raise SystemExit(0)
if not isinstance(data, dict) or not data.get("project_update"):
    raise SystemExit(0)
data["project_update"] = False
data.setdefault("log", []).append(
    datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    + " project: update-project.sh завершился, панель не перезапускалась")
try:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
except OSError:
    pass
PY
    chgrp "${PANEL_GID:-10001}" "$f" 2>/dev/null || true
    chmod 660 "$f" 2>/dev/null || true
}

[ "$(id -u)" = 0 ] || { log "FAIL: нужен root"; exit 1; }
[ -n "$DIR" ] || { log "FAIL: пустой --dir"; exit 1; }
case "$DIR" in /*) ;; *) log "FAIL: --dir должен быть абсолютным"; exit 1 ;; esac
if [ "$SKIP_PANEL" = 1 ] && [ -n "$IMAGE_TAR" ]; then
    log "FAIL: --image-tar и --skip-panel несовместимы"; exit 2
fi
if [ -n "$IMAGE_TAR" ]; then
    case "$IMAGE_TAR" in /*) ;; *) log "FAIL: --image-tar должен быть абсолютным путём"; exit 2 ;; esac
    [ -f "$IMAGE_TAR" ] || { log "FAIL: нет файла образа: $IMAGE_TAR"; exit 2; }
fi
if [ -n "$SOURCE_TAR" ]; then
    case "$SOURCE_TAR" in /*) ;; *) log "FAIL: --source-tar должен быть абсолютным путём"; exit 2 ;; esac
    [ -f "$SOURCE_TAR" ] || { log "FAIL: нет файла исходников: $SOURCE_TAR"; exit 2; }
fi
if [ -n "$SHA" ]; then
    case "$SHA" in
        *[!0-9a-fA-F]*) log "FAIL: --sha должен быть hex-хэшем коммита"; exit 2 ;;
    esac
    [ "${#SHA}" -eq 40 ] || { log "FAIL: --sha должен быть полным 40-символьным SHA"; exit 2; }
else
    case "$REF" in
        ''|*[!A-Za-z0-9._/-]*|*..*) log "FAIL: недопустимое имя ветки --ref"; exit 2 ;;
    esac
fi

log "=== обновление проекта (${SHA:-$REF}) ==="
if [ -n "$SHA" ]; then
    # Архив конкретного коммита неизменяем (в отличие от ветки main).
    URL="https://github.com/Death-Router/smart-dpi-vpn/archive/$SHA.tar.gz"
    REVISION_VALUE="$SHA"
else
    URL="https://github.com/Death-Router/smart-dpi-vpn/archive/refs/heads/$REF.tar.gz"
    REVISION_VALUE="$REF"
fi
TMP=$(mktemp -d /tmp/sdv-update-XXXXXX)
trap 'clear_project_update; rm -rf "$TMP"' EXIT

cleanup_old() {
    local keep="${PROJECT_OLD_KEEP:-3}" n=0 old
    case "$keep" in ''|*[!0-9]*) keep=3 ;; esac
    while IFS= read -r old; do
        [ -n "$old" ] || continue
        n=$((n + 1))
        [ "$n" -gt "$keep" ] && rm -rf -- "$old"
    done < <(ls -1dt "$DIR".old-* 2>/dev/null || true)
}

if [ -n "$SOURCE_TAR" ]; then
    log "использую локальный архив исходников: $SOURCE_TAR"
    cp -- "$SOURCE_TAR" "$TMP/src.tar.gz" \
        || { log "FAIL: не смог скопировать $SOURCE_TAR"; exit 1; }
else
    log "скачиваю $URL"
    # Прямой маршрут может упираться в подмену DNS/блокировку (ТСПУ), поэтому
    # при неудаче пробуем через socks активного VLESS (sing-box 127.0.0.1:10809):
    # --socks5-hostname резолвит имя на стороне прокси, минуя локальный DNS.
    SOCKS_PROXY=${UPDATE_PROJECT_SOCKS:-127.0.0.1:10809}
    CURL_OPTS=(-fsSL --proto '=https' --connect-timeout 10 --retry 2 --retry-delay 1 --max-time 180)
    if ! curl "${CURL_OPTS[@]}" "$URL" -o "$TMP/src.tar.gz"; then
        log "прямое скачивание не удалось — пробую через VLESS socks $SOCKS_PROXY"
        curl "${CURL_OPTS[@]}" --socks5-hostname "$SOCKS_PROXY" "$URL" -o "$TMP/src.tar.gz" \
            || { log "FAIL: скачивание не удалось (напрямую и через $SOCKS_PROXY)"; exit 1; }
    fi
fi
mkdir -p "$TMP/new"
tar -xzf "$TMP/src.tar.gz" -C "$TMP/new" --strip-components=1 \
    || { log "FAIL: распаковка не удалась"; exit 1; }
[ -f "$TMP/new/packaging/install.sh" ] || { log "FAIL: в архиве нет packaging/install.sh"; exit 1; }
[ -f "$TMP/new/packaging/scripts/install-panel.sh" ] || { log "FAIL: в архиве нет install-panel.sh"; exit 1; }
printf '%s\n' "$REVISION_VALUE" > "$TMP/new/REVISION"

OLD="$DIR.old-$(date +%Y%m%d-%H%M%S)"
if [ -d "$DIR" ]; then
    log "откладываю старый каталог: $OLD"
    mv "$DIR" "$OLD" || { log "FAIL: не смог отодвинуть $DIR"; exit 1; }
fi
mv "$TMP/new" "$DIR" || { log "FAIL: не смог поставить новый каталог"; exit 1; }
chmod -R u+rwX,go+rX "$DIR"
cleanup_old

log "установка роутерной части"
cd "$DIR" || exit 1
if ! YES=1 bash packaging/install.sh install; then
    log "FAIL: install.sh install завершился с ошибкой"
    exit 1
fi

if [ "$SKIP_PANEL" = 1 ]; then
    log "панель не трогаю (--skip-panel)"
elif [ -n "$IMAGE_TAR" ]; then
    log "установка панели из готового образа $IMAGE_TAR (контейнер перезапустится)"
    if ! bash packaging/scripts/install-panel.sh --yes --image-tar "$IMAGE_TAR"; then
        log "FAIL: install-panel.sh (--image-tar) завершился с ошибкой"
        exit 1
    fi
else
    log "пересборка панели (контейнер перезапустится)"
    if ! bash packaging/scripts/install-panel.sh --yes; then
        log "FAIL: install-panel.sh завершился с ошибкой"
        exit 1
    fi
fi
cleanup_old
log "=== проект обновлён: ${SHA:-$REF} ==="
exit 0
