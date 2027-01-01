#!/bin/bash
# patch-awg-quick.sh [path=/usr/bin/awg-quick]
# Переводит upstream awg-quick с /etc/amnezia/amneziawg на /etc/smart-dpi-vpn/awg,
# чтобы после этапа 2 (удаление симлинка /etc/amnezia) AWG-транспорт продолжал
# находить awg0.conf по имени интерфейса.
#
# Коды выхода:
#   0 — путь уже новый или успешно заменён;
#   2 — старый путь в файле не найден (другой формат upstream): вызывающие
#       install/update-скрипты обязаны считать это ошибкой и откатываться;
#   1 — ошибка (нет файла, не удалось записать).
set -eu

Q="${1:-/usr/bin/awg-quick}"
OLD='/etc/amnezia/amneziawg/'
NEW='/etc/smart-dpi-vpn/awg/'

[ -f "$Q" ] || { echo "patch-awg-quick: нет $Q" >&2; exit 1; }

if grep -qF "$NEW" "$Q"; then
    exit 0
fi
if ! grep -qF "$OLD" "$Q"; then
    echo "patch-awg-quick: в $Q не найден $OLD" >&2
    exit 2
fi

tmp=$(mktemp "${Q}.patch.XXXXXX") || exit 1
if ! sed "s#${OLD}#${NEW}#g" "$Q" > "$tmp"; then
    rm -f -- "$tmp"
    exit 1
fi
chmod --reference="$Q" "$tmp" 2>/dev/null || chmod 0755 "$tmp"
if ! mv -f -- "$tmp" "$Q"; then
    rm -f -- "$tmp"
    exit 1
fi
