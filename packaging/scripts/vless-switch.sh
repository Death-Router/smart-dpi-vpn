#!/bin/bash
# vless-switch: включить VLESS-транспорт (sing-box) вместо AmneziaWG.
#
#   vless-switch.sh link <vless://...>            # ручной импорт ссылки
#   vless-switch.sh file <path>                  # файл: vless://, outbound.json
#   vless-switch.sh sub <url|file> [--index N] [--name TEXT] [--hwid HWID]
#                                                # подписка xray-list: автоподбор
#                                                # работающего сервера
#
# Что делает:
#   1. собирает sing-box конфиг (TUN vless0 + socks 127.0.0.1:10809);
#   2. поднимает vless-client.service и ПРОВЕРЯЕТ реальный трафик через socks;
#   3. только при успехе переключает маршрут: останавливает amneziawg,
#      ставит default dev vless0 в table 100 и правила LAN<->vless0 в FORWARD;
#   4. пишет состояние (/var/lib/smart-dpi-vpn/vpn/transport = vless).
#
# При неудаче проверки прежний транспорт продолжает работать.
set -u
STATE=${VLESS_STATE:-/var/lib/smart-dpi-vpn/vless}
TRANSPORT_FILE=${VPN_TRANSPORT_FILE:-/var/lib/smart-dpi-vpn/vpn/transport}
TOOL=/usr/local/sbin/vless-tool.py
SINGBOX=/opt/sing-box/sing-box
UNIT=vless-client
BAK_ROOT=/var/backups/smart-dpi-vpn
PROBE_URL=${VLESS_PROBE_URL:-https://www.google.com/generate_204}
MAX_TRY=${VLESS_SUB_MAX_TRY:-12}

log() { logger -t vless-switch "$*" 2>/dev/null || true; echo "$*"; }
die() { echo "ошибка: $*" >&2; log "ошибка: $*"; }
fail() { echo "ошибка: $*" >&2; log "ошибка: $*"; exit 1; }

[ "$(id -u)" = 0 ] || fail "нужен root"
SOURCE=${1:-}
[ -n "$SOURCE" ] || fail "укажите источник: link|file|sub"
ARG=${2:-}
shift 2 2>/dev/null || true

OPT_SLOT=""
OPT_INDEX=""
OPT_NAME=""
OPT_HWID=""
while [ $# -gt 0 ]; do
    case "$1" in
        --slot) shift; OPT_SLOT=${1:-} ;;
        --index) shift; OPT_INDEX=${1:-} ;;
        --name) shift; OPT_NAME=${1:-} ;;
        --hwid) shift; OPT_HWID=${1:-} ;;
        *) fail "неизвестный аргумент: $1" ;;
    esac
    shift
done

[ -x "$SINGBOX" ] || fail "нет sing-box: $SINGBOX (запустите packaging/scripts/install-vless.sh)"
[ -x "$TOOL" ] || fail "нет $TOOL"
mkdir -p "$STATE"
# 2750: панель (группа 10001) читает файлы через ro-mount; setgid сохраняет
# группу на новых файлах, создаваемых root-скриптами.
chmod 2750 "$STATE" 2>/dev/null || chmod 750 "$STATE"

LAN_IF=${LAN_IF:-}
if [ -z "$LAN_IF" ] && [ -r /etc/smart-dpi-vpn/split.env ]; then
    # shellcheck disable=SC1091
    . /etc/smart-dpi-vpn/split.env
    LAN_IF=${LAN_IF:-}
fi
[ -n "$LAN_IF" ] || fail "не найден LAN_IF (нужен /etc/smart-dpi-vpn/split.env)"

TMP_OB="$STATE/outbound.json.new"
TMP_CFG="$STATE/config.json.new"
META="$STATE/active-meta.json"
CFG="$STATE/config.json"
OB="$STATE/outbound.json"
HWID_ARGS=()
[ -n "$OPT_HWID" ] && HWID_ARGS=(--hwid "$OPT_HWID")

# --- сборка конфига по источнику -----------------------------------------
SUB_SRC=""
# ссылка для режима link (прямая или из файла, чтобы не светить UUID в argv)
LINK_SRC=""
resolve_link_source() {
    LINK_SRC="$ARG"
    case "$LINK_SRC" in
        vless://*) ;;
        *)
            # панель передаёт путь к файлу со ссылкой (как и для sub)
            [ -r "$LINK_SRC" ] || fail "нет файла со ссылкой: $LINK_SRC"
            LINK_SRC=$(head -n1 "$LINK_SRC" | tr -d '\r\n')
            case "$LINK_SRC" in
                vless://*) ;;
                *) fail "в файле не vless:// ссылка" ;;
            esac
            ;;
    esac
}
resolve_sub_source() {
    SUB_SRC="$ARG"
    case "$SUB_SRC" in
        http://*|https://*|file://*) ;;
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
            resolve_link_source
            # исходный ARG (ссылка или файл с ней) — vless-tool сам прочитает
            # файл, поэтому UUID не попадает в argv даже внутреннего python
            python3 "$TOOL" link "$ARG" --outbound "$TMP_OB" --config "$TMP_CFG" \
                --meta "$META" ;;
        file)
            [ -r "$ARG" ] || fail "нет файла $ARG"
            python3 "$TOOL" file "$ARG" --outbound "$TMP_OB" --config "$TMP_CFG" ;;
        sub)
            [ -n "$ARG" ] || fail "нет ссылки/файла подписки"
            resolve_sub_source
            if [ -n "$OPT_INDEX" ]; then
                python3 "$TOOL" sub "$ARG" --index "$OPT_INDEX" --outbound "$TMP_OB" \
                    --config "$TMP_CFG" --meta "$META" "${HWID_ARGS[@]}"
            elif [ -n "$OPT_NAME" ]; then
                python3 "$TOOL" sub "$ARG" --name "$OPT_NAME" --outbound "$TMP_OB" \
                    --config "$TMP_CFG" --meta "$META" "${HWID_ARGS[@]}"
            else
                return 2  # автоподбор — вызывается отдельно по индексам
            fi ;;
        *) fail "неизвестный источник: $SOURCE (link|file|sub)" ;;
    esac
}

# --- поднять клиент и проверить реальный трафик ---------------------------
start_and_probe() {
    [ -f "$TMP_CFG" ] || return 1
    "$SINGBOX" check -c "$TMP_CFG" >/dev/null 2>&1 || { echo "sing-box отверг конфиг"; return 1; }
    mv -f "$TMP_CFG" "$CFG" || return 1
    [ -f "$TMP_OB" ] && mv -f "$TMP_OB" "$OB"
    chmod 640 "$CFG" "$OB" 2>/dev/null
    # Новый endpoint мог быть доменом (Hysteria2): сразу обновляем
    # vpn_endpoints/nozapret через vpn-core, не дожидаясь таймера 10с.
    # Иначе nfqws2 успевает обработать первые пакеты QUIC-рукопожатия.
    systemctl start vpn-core.service >/dev/null 2>&1 || true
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
cleanup_backups() {
    local keep="${VLESS_BAK_KEEP:-20}" n=0 old
    case "$keep" in ''|*[!0-9]*) keep=20 ;; esac
    [ "$keep" -ge 1 ] || keep=1
    while IFS= read -r old; do
        [ -n "$old" ] || continue
        n=$((n + 1))
        [ "$n" -gt "$keep" ] && rm -rf -- "$old"
    done < <(ls -1dt "$BAK_ROOT"/vless-* 2>/dev/null || true)
}

TS=$(date +%Y%m%d-%H%M%S)
BAK="$BAK_ROOT/vless-$TS"
mkdir -p "$BAK"
for f in outbound.json config.json active active-meta.json; do
    [ -f "$STATE/$f" ] && cp -a "$STATE/$f" "$BAK/" 2>/dev/null
done
[ -f "$TRANSPORT_FILE" ] && cp -a "$TRANSPORT_FILE" "$BAK/" 2>/dev/null
cleanup_backups
prev=$(cat "$TRANSPORT_FILE" 2>/dev/null || echo awg)

restore_prev() {
    systemctl stop "$UNIT" 2>/dev/null
    for f in outbound.json config.json active active-meta.json; do
        [ -f "$BAK/$f" ] && cp -a "$BAK/$f" "$STATE/$f"
    done
    echo "$prev" > "$TRANSPORT_FILE"
    chmod 640 "$TRANSPORT_FILE" 2>/dev/null || true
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
    candidates=$(python3 "$TOOL" sub "$ARG" --candidates "${HWID_ARGS[@]}" 2>&1) || fail "не прочитал подписку: $candidates"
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
        python3 "$TOOL" sub "$ARG" --index "$idx" --outbound "$TMP_OB" \
            --config "$TMP_CFG" --meta "$META" "${HWID_ARGS[@]}" >/dev/null 2>&1 \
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

echo vless > "$TRANSPORT_FILE"
chmod 640 "$TRANSPORT_FILE" 2>/dev/null || true
echo "$ACTIVE_LABEL" > "$STATE/active"
chmod 640 "$STATE/active" 2>/dev/null || true
if [ "$SOURCE" = link ]; then
    # Ручная ссылка: запоминаем её и метаданные, чтобы плитка в панели
    # показывала сервер и могла вернуться на него после подписки.
    umask 077
    printf '%s\n' "$LINK_SRC" > "$STATE/link.url.tmp" && mv -f "$STATE/link.url.tmp" "$STATE/link.url"
    chmod 640 "$STATE/link.url" 2>/dev/null || true
    if [ -f "$META" ]; then
        cp -f "$META" "$STATE/link-meta.json"
        chmod 640 "$STATE/link-meta.json" 2>/dev/null || true
    fi
fi
# загрузка должна поднимать именно VLESS-транспорт
systemctl enable vless-client >/dev/null 2>&1 || true
systemctl disable amneziawg >/dev/null 2>&1 || true

code=$(curl -s -o /dev/null -m 12 -w '%{http_code}' --socks5-hostname 127.0.0.1:10809 "$PROBE_URL" 2>/dev/null)
log "транспорт переключён на VLESS ($ACTIVE_LABEL), проверка: HTTP $code"
exit 0
