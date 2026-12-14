#!/bin/bash
# update-project: обновить исходники проекта с GitHub и переустановить.
#
# Запускается панелью через `systemd-run` (отдельный юнит), потому что
# пересборка панели перезапускает контейнер, из которого пришёл запрос.
# Лог: /var/log/smart-dpi-project-update.log
#
#   update-project.sh [--sha <hash>] [--ref main] [--dir /opt/smart-dpi-vpn.src]
set -u
SHA=""
REF="main"
DIR=/opt/smart-dpi-vpn.src
LOG=/var/log/smart-dpi-project-update.log

while [ $# -gt 0 ]; do
    case "$1" in
        --sha) SHA="${2:-}"; shift ;;
        --ref) REF="${2:-main}"; shift ;;
        --dir) DIR="${2:-}"; shift ;;
        -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
    esac
    shift
done

mkdir -p "$(dirname "$LOG")"
: > "$LOG"
exec >>"$LOG" 2>&1
log() { echo "$(date '+%F %T') $*"; }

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
    chmod 600 "$f" 2>/dev/null || true
}

[ "$(id -u)" = 0 ] || { log "FAIL: нужен root"; exit 1; }
[ -n "$DIR" ] || { log "FAIL: пустой --dir"; exit 1; }
case "$DIR" in /*) ;; *) log "FAIL: --dir должен быть абсолютным"; exit 1 ;; esac

log "=== обновление проекта ($REF, ${SHA:-latest}) ==="
URL="https://github.com/Death-Router/smart-dpi-vpn/archive/refs/heads/$REF.tar.gz"
TMP=$(mktemp -d /tmp/sdv-update-XXXXXX)
trap 'clear_project_update; rm -rf "$TMP"' EXIT

log "скачиваю $URL"
curl -fsSL --retry 2 --max-time 180 "$URL" -o "$TMP/src.tar.gz" \
    || { log "FAIL: скачивание не удалось"; exit 1; }
mkdir -p "$TMP/new"
tar -xzf "$TMP/src.tar.gz" -C "$TMP/new" --strip-components=1 \
    || { log "FAIL: распаковка не удалась"; exit 1; }
[ -f "$TMP/new/packaging/install.sh" ] || { log "FAIL: в архиве нет packaging/install.sh"; exit 1; }
[ -f "$TMP/new/packaging/scripts/install-panel.sh" ] || { log "FAIL: в архиве нет install-panel.sh"; exit 1; }
if [ -n "$SHA" ]; then
    printf '%s\n' "$SHA" > "$TMP/new/REVISION"
fi

OLD="$DIR.old-$(date +%Y%m%d-%H%M%S)"
if [ -d "$DIR" ]; then
    log "откладываю старый каталог: $OLD"
    mv "$DIR" "$OLD" || { log "FAIL: не смог отодвинуть $DIR"; exit 1; }
fi
mv "$TMP/new" "$DIR" || { log "FAIL: не смог поставить новый каталог"; exit 1; }
chmod -R u+rwX,go+rX "$DIR"

log "установка роутерной части"
cd "$DIR" || exit 1
if ! YES=1 bash packaging/install.sh install; then
    log "FAIL: install.sh install завершился с ошибкой"
    exit 1
fi

log "пересборка панели (контейнер перезапустится)"
if ! bash packaging/scripts/install-panel.sh --yes; then
    log "FAIL: install-panel.sh завершился с ошибкой"
    exit 1
fi
log "=== проект обновлён: ${SHA:-$REF} ==="
exit 0
