#!/bin/bash
# preflight-stage2: read-only проверка готовности ко второму этапу переезда
# путей (10.0.0). Запускать на машинах 9.8.x ДО обновления на 10.0.0: после
# этапа 2 старые симлинки уже удалены, и проверки на них не применимы.
# Ничего не изменяет, не удаляет и не перезапускает сервисы.
#
# Переменные окружения (для тестов и нестандартной раскладки):
#   PREFLIGHT_ROOT      — префикс корня (например, временный каталог в тестах);
#   PREFLIGHT_SRC_DIR   — каталог исходников проекта (где app/version.py);
#   PREFLIGHT_SYSTEMCTL — путь к systemctl (для тестового стенда).
#
# Выход: 0 только если FAIL=0, иначе 1.
set -u

ROOT="${PREFLIGHT_ROOT:-}"
ROOT="${ROOT%/}"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)

pass=0
fail=0
ok()  { pass=$((pass + 1)); printf 'PASS %s\n' "$1"; }
bad() { fail=$((fail + 1)); printf 'FAIL %s\n' "$1"; }

if [ -n "${PREFLIGHT_SRC_DIR:-}" ]; then
    SRC="$PREFLIGHT_SRC_DIR"
elif [ -f "$SCRIPT_DIR/../../app/version.py" ]; then
    SRC=$(cd "$SCRIPT_DIR/../.." && pwd)
elif [ -f "/opt/smart-dpi-vpn.src/app/version.py" ]; then
    SRC="/opt/smart-dpi-vpn.src"
else
    SRC=""
fi

is_symlink_to() {
    local link="$1" target="$2"
    [ -L "$link" ] || return 1
    [ "$(readlink -f "$link")" = "$(readlink -f "$target")" ]
}

# 1) Версия проекта в исходниках
VERSION=""
if [ -n "$SRC" ] && [ -f "$SRC/app/version.py" ]; then
    VERSION=$(sed -n 's/^WEB_VERSION = "\([^"]*\)".*/\1/p' "$SRC/app/version.py" | head -n1)
fi
if [ -z "$VERSION" ]; then
    bad "версия проекта не найдена (app/version.py${SRC:+ в $SRC})"
elif [ "$(printf '%s\n%s\n' "9.8.4" "$VERSION" | sort -V | head -n1)" = "9.8.4" ]; then
    ok "версия проекта $VERSION ≥ 9.8.4"
else
    bad "версия проекта $VERSION < 9.8.4"
fi

# 2) Старые пути — симлинки на новые
for pair in \
    "/etc/amnezia:/etc/smart-dpi-vpn" \
    "/var/lib/amnezia:/var/lib/smart-dpi-vpn" \
    "/var/backups/amnezia-split:/var/backups/smart-dpi-vpn"
do
    old="${pair%%:*}"
    new="${pair##*:}"
    old_p="$ROOT$old"
    new_p="$ROOT$new"
    if [ -d "$new_p" ] && is_symlink_to "$old_p" "$new_p"; then
        ok "$old → $new"
    else
        bad "$old должен быть симлинком на $new"
    fi
done

run_old="$ROOT/run/amnezia-smart"
run_new="$ROOT/run/smart-dpi-vpn"
if [ -e "$run_old" ] || [ -L "$run_old" ]; then
    if is_symlink_to "$run_old" "$run_new"; then
        ok "/run/amnezia-smart → /run/smart-dpi-vpn"
    else
        bad "/run/amnezia-smart существует, но не является симлинком на /run/smart-dpi-vpn"
    fi
else
    ok "/run/amnezia-smart отсутствует (legacy-run-путь не требуется)"
fi

# 3) Новые файлы/каталоги и права 700 на состоянии и бэкапах
for rel in "/etc/smart-dpi-vpn/split.env" "/etc/smart-dpi-vpn/awg/awg0.conf"; do
    if [ -f "$ROOT$rel" ]; then
        ok "файл $rel есть"
    else
        bad "нет файла $rel"
    fi
done
for rel in "/var/lib/smart-dpi-vpn" "/var/backups/smart-dpi-vpn"; do
    p="$ROOT$rel"
    if [ ! -d "$p" ]; then
        bad "нет каталога $rel"
        continue
    fi
    mode=$(stat -c '%a' "$p" 2>/dev/null || echo '?')
    if [ "$mode" = "700" ]; then
        ok "каталог $rel (права 700)"
    else
        bad "права каталога $rel = $mode (ожидается 700)"
    fi
done

# 4) awg-quick пропатчен на новый путь и patch-скрипт на месте
awgq="$ROOT/usr/bin/awg-quick"
if [ -f "$awgq" ] &&
   grep -qF '/etc/smart-dpi-vpn/awg/' "$awgq" &&
   ! grep -qF '/etc/amnezia/amneziawg/' "$awgq"; then
    ok "/usr/bin/awg-quick использует /etc/smart-dpi-vpn/awg/"
else
    bad "/usr/bin/awg-quick не пропатчен (нужен /etc/smart-dpi-vpn/awg/ без /etc/amnezia/amneziawg/)"
fi
if [ -f "$ROOT/usr/local/sbin/patch-awg-quick.sh" ]; then
    ok "/usr/local/sbin/patch-awg-quick.sh на месте"
else
    bad "нет /usr/local/sbin/patch-awg-quick.sh"
fi

# 5) SQLite: schema 10 и маркер storage=sqlite
db_path="$ROOT/var/lib/zapret2/zapret2.sqlite3"
if [ ! -f "$db_path" ]; then
    bad "нет SQLite-БД /var/lib/zapret2/zapret2.sqlite3"
elif ! command -v python3 >/dev/null 2>&1; then
    bad "python3 не найден — невозможно проверить SQLite"
else
    db_info=$(python3 - "$db_path" <<'PY'
import json
import sqlite3
import sys

path = sys.argv[1]
try:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT version FROM schema_meta ORDER BY version DESC LIMIT 1"
    ).fetchone()
    version = row[0] if row is not None else "?"
except Exception as exc:  # noqa: BLE001
    print(f"{type(exc).__name__}\t{type(exc).__name__}")
    raise SystemExit(0)

try:
    marker_row = conn.execute(
        "SELECT value_json FROM vpn_core_runtime WHERE key = 'storage'"
    ).fetchone()
    marker = "?"
    if marker_row is not None:
        raw = marker_row[0]
        try:
            marker = json.loads(raw)
        except (TypeError, ValueError):
            marker = raw
finally:
    conn.close()
print(f"{version}\t{marker}")
PY
)
    schema=$(printf '%s' "$db_info" | cut -f1)
    marker=$(printf '%s' "$db_info" | cut -f2)
    if [ "$schema" = "10" ]; then
        ok "SQLite schema=$schema"
    else
        bad "SQLite schema=${schema:-?} (ожидается 10)"
    fi
    if [ "$marker" = "sqlite" ]; then
        ok "маркер vpn_core_runtime.storage=sqlite"
    else
        bad "маркер vpn_core_runtime.storage=${marker:-?} (ожидается sqlite)"
    fi
fi

# 6) Базовые сервисы и транспортный юнит
SYSTEMCTL="${PREFLIGHT_SYSTEMCTL:-systemctl}"
for unit in smart-dpi-agent vpn-core.timer smart-dns dnsmasq zapret2; do
    if "$SYSTEMCTL" is-active --quiet "$unit" >/dev/null 2>&1; then
        ok "служба $unit active"
    else
        bad "служба $unit не active"
    fi
done
transport_file="$ROOT/var/lib/smart-dpi-vpn/vpn/transport"
transport=$(tr -d '[:space:]' < "$transport_file" 2>/dev/null || true)
case "$transport" in
    vless) transport_unit="vless-client" ;;
    awg)   transport_unit="amneziawg" ;;
    *)     transport_unit="" ;;
esac
if [ -z "$transport_unit" ]; then
    bad "не удалось определить транспорт в /var/lib/smart-dpi-vpn/vpn/transport"
elif "$SYSTEMCTL" is-active --quiet "$transport_unit" >/dev/null 2>&1; then
    ok "транспорт $transport: $transport_unit active"
else
    bad "транспорт $transport: $transport_unit не active"
fi

# 7) Нет явных ссылок на legacy-пути в системных юнитах
units_dir="$ROOT/etc/systemd/system"
if [ ! -d "$units_dir" ]; then
    ok "каталог /etc/systemd/system отсутствует — legacy-ссылок в юнитах нет"
else
    old_refs=$(grep -RIlE \
        '/(etc/amnezia|var/lib/amnezia|var/backups/amnezia-split|run/amnezia-smart)(/|["[:space:]]|$)' \
        "$units_dir" 2>/dev/null || true)
    if [ -n "$old_refs" ]; then
        names=$(printf '%s\n' "$old_refs" | sed "s#^${ROOT}##" | sort | tr '\n' ' ')
        bad "в systemd-юнитах есть legacy-пути: $names"
    else
        ok "в systemd-юнитах нет ссылок на legacy-пути"
    fi
fi

echo "---"
echo "PASS=$pass FAIL=$fail"
[ "$fail" -eq 0 ]
