#!/bin/bash
# pool-export: архив пула AmneziaWG для переноса на другую машину.
#
#   sudo pool-export.sh [файл.tgz] [--with-state]
#
# Внутри: servers/ (рабочий пул) и servers-disabled/ (отключённые).
# С --with-state добавляет /var/lib/amnezia (активный сервер и память ok/fail).
#
# ВНИМАНИЕ: архив содержит приватные ключи. Передавайте только по SSH/scp
# или через зашифрованный канал, не почтой и не в мессенджерах.
set -u
OUT=""
WITH_STATE=0
for a in "$@"; do
    case "$a" in
        --with-state) WITH_STATE=1 ;;
        -*) echo "неизвестный аргумент: $a"; exit 1 ;;
        *) OUT="$a" ;;
    esac
done
[ "$(id -u)" = 0 ] || { echo "нужен root"; exit 1; }
BASE=/etc/amnezia/amneziawg
[ -d "$BASE/servers" ] || { echo "нет $BASE/servers — AmneziaWG не установлен?"; exit 1; }
[ -n "$OUT" ] || OUT="/root/awg-pool-$(date +%Y%m%d-%H%M).tgz"

items="servers"
[ -d "$BASE/servers-disabled" ] && items="$items servers-disabled"
state_args=""
if [ "$WITH_STATE" = 1 ] && [ -d /var/lib/amnezia ]; then
    state_args="-C / var/lib/amnezia"
fi

# собираем из двух корней: сначала etc, потом (опционально) var
tmp=$(mktemp -d)
cp -a "$BASE/servers" "$tmp/" 2>/dev/null || true
[ -d "$BASE/servers-disabled" ] && cp -a "$BASE/servers-disabled" "$tmp/" 2>/dev/null || true
[ "$WITH_STATE" = 1 ] && cp -aR /var/lib/amnezia "$tmp/var-state" 2>/dev/null || true

( umask 077; tar -czf "$OUT" -C "$tmp" . )
rm -rf "$tmp"
chmod 600 "$OUT"

echo "архив: $OUT"
echo "размер: $(du -h "$OUT" | cut -f1)"
echo "sha256: $(sha256sum "$OUT" | cut -d' ' -f1)"
echo
echo "серверы в пуле: $(ls "$BASE/servers"/*.conf 2>/dev/null | xargs -r -n1 basename | sed 's/\.conf$//' | tr '\n' ' ')"
[ -d "$BASE/servers-disabled" ] && echo "отключённые:    $(ls "$BASE/servers-disabled"/*.conf 2>/dev/null | xargs -r -n1 basename | sed 's/\.conf$//' | tr '\n' ' ')"
echo
echo "Передача (пример):"
echo "  scp -i <ключ> $OUT root@НОВАЯ_МАШИНА:/root/"
echo "Импорт на новой машине:"
echo "  sudo pool-import.sh /root/$(basename "$OUT") --activate"
