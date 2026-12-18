#!/bin/bash
# vless-switch: включить VLESS-транспорт (sing-box) вместо AmneziaWG.
#
#   vless-switch.sh link <vless://...>            # ручной импорт ссылки
#   vless-switch.sh file <path>                  # файл: vless://, outbound.json
#   vless-switch.sh premium <cc> [--slot UUID]   # конфиг страны через gateway
#   vless-switch.sh sub <url|file> [--index N] [--name TEXT]
#                                                # подписка xray-list: автоподбор
#                                                # работающего сервера
#
# Что делает:
#   1. собирает sing-box конфиг (TUN vless0 + socks 127.0.0.1:10809);
#   2. поднимает vless-client.service и ПРОВЕРЯЕТ реальный трафик через socks;
#   3. только при успехе переключает маршрут: останавливает amneziawg,
#      ставит default dev vless0 в table 100 и правила LAN<->vless0 в FORWARD;
#   4. пишет состояние (/var/lib/amnezia/premium/transport = vless).
#
# При неудаче проверки прежний транспорт продолжает работать.
set -u
STATE=${VLESS_STATE:-/var/lib/amnezia/vless}
PREMIUM_STATE=${PREMIUM_STATE:-/var/lib/amnezia/premium}
TOOL=/usr/local/sbin/vless-tool.py
FETCH=/usr/local/sbin/premium_fetch.py
SINGBOX=/opt/sing-box/sing-box
UNIT=vless-client
BAK_ROOT=/var/backups/amnezia-split
PROBE_URL=${VLESS_PROBE_URL:-https://www.google.com/generate_204}
MAX_TRY=${VLESS_SUB_MAX_TRY:-12}

log() { logger -t vless-switch "$*" 2>/dev/null || true; echo "$*"; }
die() { echo "ошибка: $*" >&2; log "ошибка: $*"; }
fail() { echo "ошибка: $*" >&2; log "ошибка: $*"; exit 1; }

[ "$(id -u)" = 0 ] || fail "нужен root"
SOURCE=${1:-}
[ -n "$SOURCE" ] || fail "укажите источник: link|file|premium|sub"
ARG=${2:-}
shift 2 2>/dev/null || true

OPT_SLOT=""
OPT_INDEX=""
OPT_NAME=""
while [ $# -gt 0 ]; do
    case "$1" in
        --slot) shift; OPT_SLOT=${1:-} ;;
        --index) shift; OPT_INDEX=${1:-} ;;
        --name) shift; OPT_NAME=${1:-} ;;
        *) fail "неизвестный аргумент: $1" ;;
    esac
    shift
done

[ -x "$SINGBOX" ] || fail "нет sing-box: $SINGBOX (запустите packaging/scripts/install-vless.sh)"
[ -x "$TOOL" ] || fail "нет $TOOL"
mkdir -p "$STATE"
chmod 700 "$STATE"

LAN_IF=${LAN_IF:-}
if [ -z "$LAN_IF" ] && [ -r /etc/amnezia/split.env ]; then
    # shellcheck disable=SC1091
    . /etc/amnezia/split.env
    LAN_IF=${LAN_IF:-}
fi
[ -n "$LAN_IF" ] || fail "не найден LAN_IF (нужен /etc/amnezia/split.env)"

TMP_OB="$STATE/outbound.json.new"
TMP_CFG="$STATE/config.json.new"
META="$STATE/active-meta.json"
CFG="$STATE/config.json"
OB="$STATE/outbound.json"

# --- сборка конфига по источнику -----------------------------------------
SUB_SRC=""
resolve_sub_source() {
    SUB_SRC="$ARG"
    case "$SUB_SRC" in
        http://*|https://*) ;;
        *)
            # панель передаёт путь к файлу с URL подписки (чтобы не светить
            # токен в аргументах процесса)
            [ -r "$SUB_SRC" ] || fail "нет файла с URL подписки: $SUB_SRC"
            SUB_SRC=$(head -n1 "$SUB_SRC" | tr -d '\r\n')
            case "$SUB_SRC" in
                http://*|https://*) ;;
                *) fail "в файле не URL подписки" ;;
            esac
            ;;
    esac
}

build_config() {
    rm -f "$TMP_OB" "$TMP_CFG" "$META"
    case "$SOURCE" in
        link)
            [ -n "$ARG" ] || fail "нет vless:// ссылки"
            python3 "$TOOL" link "$ARG" --outbound "$TMP_OB" --config "$TMP_CFG" \
                --meta "$META" ;;
        file)
            [ -r "$ARG" ] || fail "нет файла $ARG"
            python3 "$TOOL" file "$ARG" --outbound "$TMP_OB" --config "$TMP_CFG" ;;
        premium)
            [ -n "$ARG" ] || fail "укажите страну"
            if [ -f "$PREMIUM_STATE/freeze" ]; then
                fail "Premium VLESS заморожен: $(cat "$PREMIUM_STATE/freeze")"
            fi
            local slot_args=()
            if [ -n "$OPT_SLOT" ]; then
                slot_args=(--slot "$OPT_SLOT")
            elif [ -r "$PREMIUM_STATE/router-slots" ]; then
                # shellcheck disable=SC1091
                . "$PREMIUM_STATE/router-slots" 2>/dev/null || true
                if [ "${ACTIVE:-A}" = A ] && [ -n "${SLOT_B:-}" ]; then slot_args=(--slot "$SLOT_B")
                elif [ -n "${SLOT_A:-}" ]; then slot_args=(--slot "$SLOT_A"); fi
            fi
            python3 "$FETCH" fetch "$ARG" --proto vless "${slot_args[@]}" --out "$TMP_OB" || return 1
            python3 "$TOOL" build --outbound-file "$TMP_OB" --config "$TMP_CFG" ;;
        sub)
            [ -n "$ARG" ] || fail "нет ссылки/файла подписки"
            resolve_sub_source
            if [ -n "$OPT_INDEX" ]; then
                python3 "$TOOL" sub "$SUB_SRC" --index "$OPT_INDEX" --outbound "$TMP_OB" \
                    --config "$TMP_CFG" --meta "$META"
            elif [ -n "$OPT_NAME" ]; then
                python3 "$TOOL" sub "$SUB_SRC" --name "$OPT_NAME" --outbound "$TMP_OB" \
                    --config "$TMP_CFG" --meta "$META"
            else
                return 2  # автоподбор — вызывается отдельно по индексам
            fi ;;
        *) fail "неизвестный источник: $SOURCE (link|file|premium|sub)" ;;
    esac
}

# --- поднять клиент и проверить реальный трафик ---------------------------
start_and_probe() {
    [ -f "$TMP_CFG" ] || return 1
    "$SINGBOX" check -c "$TMP_CFG" >/dev/null 2>&1 || { echo "sing-box отверг конфиг"; return 1; }
    mv -f "$TMP_CFG" "$CFG" || return 1
    [ -f "$TMP_OB" ] && mv -f "$TMP_OB" "$OB"
    chmod 600 "$CFG" "$OB" 2>/dev/null
    systemctl stop "$UNIT" 2>/dev/null
    systemctl start "$UNIT" || return 1
    local i code=000
    for i in $(seq 1 15); do
        ip link show vless0 >/dev/null 2>&1 && break
        sleep 1
    done
    ip link show vless0 >/dev/null 2>&1 || { echo "TUN vless0 не поднялся"; return 1; }
    for i in $(seq 1 3); do
        code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' --socks5-hostname 127.0.0.1:10809 "$PROBE_URL" 2>/dev/null)
        case "$code" in 200|204|301|302) return 0 ;; esac
        sleep 1
    done
    echo "проверка трафика не прошла (HTTP $code)"
    return 1
}

# --- бэкап текущего состояния --------------------------------------------
TS=$(date +%Y%m%d-%H%M%S)
BAK="$BAK_ROOT/vless-$TS"
mkdir -p "$BAK"
for f in outbound.json config.json active active-meta.json; do
    [ -f "$STATE/$f" ] && cp -a "$STATE/$f" "$BAK/" 2>/dev/null
done
[ -f "$PREMIUM_STATE/transport" ] && cp -a "$PREMIUM_STATE/transport" "$BAK/" 2>/dev/null
prev=$(cat "$PREMIUM_STATE/transport" 2>/dev/null || echo awg)

restore_prev() {
    systemctl stop "$UNIT" 2>/dev/null
    for f in outbound.json config.json active active-meta.json; do
        [ -f "$BAK/$f" ] && cp -a "$BAK/$f" "$STATE/$f"
    done
    echo "$prev" > "$PREMIUM_STATE/transport"
    if [ "$prev" = awg ]; then
        systemctl start amneziawg 2>/dev/null
    else
        systemctl start "$UNIT" 2>/dev/null
    fi
}

# --- выбор и проверка конфига --------------------------------------------
ACTIVE_LABEL=""
if [ "$SOURCE" = sub ] && [ -z "$OPT_INDEX" ] && [ -z "$OPT_NAME" ]; then
    log "подписка: автоподбор сервера"
    resolve_sub_source
    candidates=$(python3 "$TOOL" sub "$SUB_SRC" --candidates 2>&1) || fail "не прочитал подписку: $candidates"
    [ -n "$candidates" ] || fail "в подписке нет поддерживаемых серверов"
    ok=0; tried=0; last_name=""
    while IFS=$'\t' read -r idx name transport server port; do
        [ -n "$idx" ] || continue
        tried=$((tried + 1))
        [ "$tried" -gt "$MAX_TRY" ] && break
        # быстрая отбраковка недоступных по TCP серверов.
        # server/port приходят из подписки (недоверенные данные): передаём их
        # аргументами, а не подстановкой в текст команды — иначе «host; cmd»
        # из подписки выполнится от root.
        if [ -n "${server:-}" ] && [ -n "${port:-}" ] \
           && ! timeout 3 bash -c 'exec 3<>/dev/tcp/"$1"/"$2"' _ "$server" "$port" 2>/dev/null; then
            log "sub#$idx: $name — TCP $server:$port недоступен, пропускаю"
            continue
        fi
        log "пробую sub#$idx: $name ($transport)"
        rm -f "$TMP_OB" "$TMP_CFG" "$META"
        python3 "$TOOL" sub "$SUB_SRC" --index "$idx" --outbound "$TMP_OB" \
            --config "$TMP_CFG" --meta "$META" >/dev/null 2>&1 \
            || { rm -f "$TMP_CFG" "$TMP_OB"; continue; }
        if start_and_probe; then
            ok=1; ACTIVE_LABEL="sub/$name"; last_name="$name"
            break
        fi
    done <<< "$candidates"
    [ "$ok" = 1 ] || { systemctl stop "$UNIT" 2>/dev/null; restore_prev; fail "ни один сервер подписки не прошёл проверку"; }
    log "выбран сервер: $last_name (sub)"
else
    build_config || { restore_prev; fail "не удалось собрать конфиг"; }
    start_and_probe || {
        journalctl -u "$UNIT" -n 15 --no-pager 2>/dev/null | tail -15
        systemctl stop "$UNIT" 2>/dev/null
        restore_prev
        fail "VLESS не прошёл проверку трафика"
    }
    case "$SOURCE" in
        premium) ACTIVE_LABEL="premium/$ARG" ;;
        sub) ACTIVE_LABEL="sub/$(basename "$ARG")" ;;
        *) ACTIVE_LABEL="$SOURCE" ;;
    esac
    # имя из meta — только для подписки: ручная ссылка и file остаются link/file
    if [ "$SOURCE" = sub ] && [ -f "$META" ]; then
        meta_name=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("name",""))' "$META" 2>/dev/null || true)
        [ -n "$meta_name" ] && ACTIVE_LABEL="sub/$meta_name"
    fi
fi

# --- переключение маршрута ------------------------------------------------
systemctl stop amneziawg 2>/dev/null || true
for _ in $(seq 1 10); do ip link show awg0 >/dev/null 2>&1 || break; sleep 0.5; done

ip route replace default dev vless0 table 100 || { restore_prev; fail "не поставил маршрут в table 100"; }
ip rule show 2>/dev/null | grep -q 'fwmark 0x100/0x100 lookup 100' \
    || ip rule add pref 100 fwmark 0x100/0x100 lookup 100 || { restore_prev; fail "не добавил ip rule"; }

if [ -x /usr/local/sbin/ensure-main-forward.sh ]; then
    /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" "$BAK_ROOT" --iface vless0 || true
fi

echo vless > "$PREMIUM_STATE/transport"
echo "$ACTIVE_LABEL" > "$STATE/active"
if [ "$SOURCE" = link ]; then
    # Ручная ссылка: запоминаем её и метаданные, чтобы плитка в панели
    # показывала сервер и могла вернуться на него после подписки.
    umask 077
    printf '%s\n' "$ARG" > "$STATE/link.url.tmp" && mv -f "$STATE/link.url.tmp" "$STATE/link.url"
    chmod 600 "$STATE/link.url" 2>/dev/null || true
    if [ -f "$META" ]; then
        cp -f "$META" "$STATE/link-meta.json"
        chmod 600 "$STATE/link-meta.json" 2>/dev/null || true
    fi
fi
# загрузка должна поднимать именно VLESS-транспорт
systemctl enable vless-client >/dev/null 2>&1 || true
systemctl disable amneziawg >/dev/null 2>&1 || true

code=$(curl -s -o /dev/null -m 12 -w '%{http_code}' --socks5-hostname 127.0.0.1:10809 "$PROBE_URL" 2>/dev/null)
log "транспорт переключён на VLESS ($ACTIVE_LABEL), проверка: HTTP $code"
exit 0
