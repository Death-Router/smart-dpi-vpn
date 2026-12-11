#!/bin/bash
# pool-import: развернуть пул AmneziaWG из архива pool-export.
#
#   sudo pool-import.sh архив.tgz [--dest DIR] [--activate] [--force]
#
# --dest DIR   распаковать в DIR (по умолчанию /etc/amnezia/amneziawg)
# --activate   перезапустить amneziawg и активировать сервер из состояния
# --force      не спрашивать подтверждения при перезаписи существующего пула
set -u
ARCH=""
DEST=/etc/amnezia/amneziawg
ACT=0
FORCE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dest) DEST="$2"; shift ;;
        --activate) ACT=1 ;;
        --force) FORCE=1 ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        -*) echo "неизвестный аргумент: $1"; exit 1 ;;
        *) ARCH="$1" ;;
    esac
    shift
done
[ "$(id -u)" = 0 ] || { echo "нужен root"; exit 1; }
[ -n "$ARCH" ] && [ -f "$ARCH" ] || { echo "укажите существующий архив"; exit 1; }

echo "архив: $ARCH"
echo "содержимое:"
tar -tzf "$ARCH" | head -n 15
echo "…"

if [ -d "$DEST/servers" ] && [ "$FORCE" != 1 ]; then
    read -r -p "В $DEST уже есть пул. Перезаписать (с бэкапом)? [y/N] " a
    case "$a" in y|Y|yes|да|д) ;; *) echo "отменено"; exit 1 ;; esac
fi

if [ -d "$DEST" ]; then
    BACKUP="$DEST.bak.$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$BACKUP"
    [ -d "$DEST/servers" ] && cp -a "$DEST/servers" "$BACKUP/" 2>/dev/null || true
    [ -d "$DEST/servers-disabled" ] && cp -a "$DEST/servers-disabled" "$BACKUP/" 2>/dev/null || true
    echo "бэкап старого пула: $BACKUP"
fi

TMP=$(mktemp -d)
tar -xzf "$ARCH" -C "$TMP"
mkdir -p "$DEST"
for d in servers servers-disabled; do
    [ -d "$TMP/$d" ] && { mkdir -p "$DEST/$d"; cp -a "$TMP/$d/." "$DEST/$d/"; }
done
# Чужой/старый пул может быть без хуков. Без PostUp не создаются table 100
# и маршруты — туннель поднимается, а LAN остаётся без связи. Дозаполняем.
for f in "$DEST"/servers/*.conf "$DEST"/servers-disabled/*.conf; do
    [ -f "$f" ] || continue
    grep -q '^PostUp' "$f" && continue
    sed -i '/^\[Interface\]/a PostUp = /usr/local/sbin/awg-hook.sh up\nPostDown = /usr/local/sbin/awg-hook.sh down' "$f"
    echo "  + хуки: $(basename "$f")"
done

chown -R root:root "$DEST"
find "$DEST" -type d -exec chmod 700 {} +
find "$DEST" -type f -exec chmod 600 {} +

# состояние (если было в архиве)
if [ -d "$TMP/var-state" ] && [ "$DEST" = "/etc/amnezia/amneziawg" ]; then
    mkdir -p /var/lib/amnezia
    cp -a "$TMP/var-state/." /var/lib/amnezia/ 2>/dev/null || true
    chmod 700 /var/lib/amnezia 2>/dev/null || true
    echo "состояние пула восстановлено (/var/lib/amnezia)"
fi
rm -rf "$TMP"

echo "серверы в пуле: $(ls "$DEST/servers"/*.conf 2>/dev/null | xargs -r -n1 basename | sed 's/\.conf$//' | tr '\n' ' ')"
[ -d "$DEST/servers-disabled" ] && echo "отключённые:    $(ls "$DEST/servers-disabled"/*.conf 2>/dev/null | xargs -r -n1 basename | sed 's/\.conf$//' | tr '\n' ' ')"

if [ "$ACT" = 1 ]; then
    active=$(cat /var/lib/amnezia/active_server 2>/dev/null || true)
    if [ -n "$active" ] && [ -f "$DEST/servers/$active.conf" ]; then
        install -m 0600 "$DEST/servers/$active.conf" "$DEST/awg0.conf"
        echo "активный сервер: $active"
    fi
    systemctl restart amneziawg || { echo "amneziawg не стартовал"; exit 1; }
    sleep 3
    if awg show awg0 latest-handshakes 2>/dev/null | grep -q .; then
        echo "туннель поднят"
    else
        echo "ВНИМАНИЕ: handshake не получен (проверьте journalctl -u amneziawg)"
    fi
fi

