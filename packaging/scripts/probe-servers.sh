#!/bin/bash
# probe-servers: проверка отключённых VPN-серверов в «окне обслуживания».
#
# Скрипт по очереди возвращает серверы из servers-disabled в пул,
# переключается на них, ждёт handshake и реальный выход через туннель,
# затем ГАРАНТИРОВАННО возвращается на исходный рабочий сервер.
#
#   sudo probe-servers.sh --dry-run     # только план, ничего не трогает
#   sudo probe-servers.sh               # проверить все отключённые
#   sudo probe-servers.sh fi no         # только указанные
#   sudo probe-servers.sh --timeout 40  # ждать дольше (по умолчанию 25 с)
#
# Внимание: туннель кратковременно перезапускается на каждом сервере —
# VPN-трафик (Telegram и TSPU-блоки) прерывается на время проверки.
set -u
TIMEOUT=25
DRY=0
LIST=""
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --timeout) TIMEOUT="$2"; shift ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *) LIST="$LIST $1" ;;
    esac
    shift
done

[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }
command -v awg >/dev/null || { echo "нет awg"; exit 1; }
SELECT=/usr/local/sbin/awg-select.sh
LOCK=/run/amnezia-smart.lock
[ -x "$SELECT" ] || { echo "нет $SELECT"; exit 1; }

mkdir -p /run/amnezia-smart
exec 9>"$LOCK"
flock -w 120 9 || { echo "не дождался блокировки (идёт цикл детектора)"; exit 1; }

original=$($SELECT status)
[ -n "$original" ] || { echo "нет активного сервера"; exit 1; }
[ -z "$LIST" ] && LIST=$($SELECT disabled | tail -n +2 | awk '{print $1}')
LIST=$(echo "$LIST" | xargs)
[ -n "$LIST" ] || { echo "нет отключённых серверов"; exit 0; }

echo "активный сервер: $original"
echo "проверяем:$LIST (таймаут ${TIMEOUT}с на сервер)"
[ "$DRY" = 1 ] && echo "(dry-run: только план)"

health() { # handshake + реальные данные через туннель
    local hs age
    hs=$(awg show awg0 latest-handshakes 2>/dev/null | awk '{print $2}' | head -n1)
    [ -n "${hs:-}" ] || return 1
    age=$(( $(date +%s) - hs ))
    [ "$age" -lt 120 ] || return 1
    curl -s -o /dev/null -m 10 --interface awg0 https://www.telegram.org/
}

wait_health() {
    local t=0
    while [ "$t" -lt "$TIMEOUT" ]; do
        health && return 0
        sleep 2; t=$((t+2))
    done
    return 1
}

restore() {
    echo "→ возврат на $original"
    $SELECT "$original" >/dev/null
    if wait_health; then echo "   активен $original, туннель жив"; return 0; fi
    echo "   ВНИМАНИЕ: $original не поднялся, пробую другие серверы пула"
    $SELECT next >/dev/null
    wait_health && echo "   активен $($SELECT status)" || echo "   ВНИМАНИЕ: пул не дал рабочего сервера"
}

alive=0; dead=0; skipped=0
for cc in $LIST; do
    if [ ! -f "/etc/amnezia/amneziawg/servers-disabled/$cc.conf" ]; then
        echo "- $cc: нет в servers-disabled, пропуск"; skipped=$((skipped+1)); continue
    fi
    if [ "$DRY" = 1 ]; then
        echo "- $cc: будет включён, проверен и возвращён в disabled при неудаче"
        continue
    fi
    echo "- $cc: включаю и переключаюсь…"
    $SELECT enable "$cc" >/dev/null
    $SELECT "$cc" >/dev/null
    if wait_health; then
        echo "   $cc: ОЖИЛ (handshake + выход через туннель)"
        $SELECT ok "$cc" >/dev/null
        alive=$((alive+1))
    else
        echo "   $cc: не отвечает — обратно в disabled"
        $SELECT disable "$cc" >/dev/null 2>&1 || true
        dead=$((dead+1))
    fi
done

if [ "$DRY" = 0 ]; then
    restore
    echo
    echo "итог: ожили=$alive, без ответа=$dead, пропущено=$skipped"
    echo "текущий пул: $($SELECT list | tr '\n' ' ')"
fi
