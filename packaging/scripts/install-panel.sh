#!/bin/bash
# install-panel: развёртывание панели smart-dpi-vpn в Docker.
#
#   sudo packaging/scripts/install-panel.sh [опции]
#
# Опции:
#   --source DIR      каталог с исходниками (Dockerfile, app/) — для сборки
#   --image-tar FILE  готовый образ (docker save .tar) вместо сборки
#   --dir DIR         каталог установки (по умолчанию /opt/smart-dpi-vpn)
#   --bind IP         адрес прослушивания (по умолчанию из прежнего .env, затем LAN-адрес split.env)
#   --port N          порт (по умолчанию из прежнего .env, затем 8090)
#   --user NAME       логин (по умолчанию admin)
#   --password PASS    пароль от 12 до 128 символов (по умолчанию генерируется)
#   --tls-cert FILE    сертификат (PEM) для HTTPS; задаётся вместе с --tls-key
#   --tls-key FILE     приватный ключ (PEM) для HTTPS
#   --build-network N  сеть docker build (по умолчанию host; "" — без --network)
#   --yes             без подтверждений
set -u
DIR=/opt/smart-dpi-vpn
BIND=""
PORT=8090
PORT_EXPLICIT=0
WEB_USER=admin
PASSWORD=""
TLS_CERT_IN=""
TLS_KEY_IN=""
SOURCE=""
IMAGE_TAR=""
YES=0
IMAGE=smart-dpi-vpn:latest
BUILD_NETWORK=${BUILD_NETWORK:-host}

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
DEFAULT_SOURCE=$(cd "$SCRIPT_DIR/../.." && pwd)

while [ $# -gt 0 ]; do
    case "$1" in
        --source) SOURCE="$2"; shift ;;
        --image-tar) IMAGE_TAR="$2"; shift ;;
        --dir) DIR="$2"; shift ;;
        --bind) BIND="$2"; shift ;;
        --port) PORT="$2"; PORT_EXPLICIT=1; shift ;;
        --user) WEB_USER="$2"; shift ;;
        --password) PASSWORD="$2"; shift ;;
        --tls-cert) TLS_CERT_IN="$2"; shift ;;
        --tls-key) TLS_KEY_IN="$2"; shift ;;
        --build-network) BUILD_NETWORK="$2"; shift ;;
        --yes|-y) YES=1 ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1"; exit 1 ;;
    esac
    shift
done

[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }

# --- docker ---------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    echo "Docker/Compose не найдены. Запустите: sudo packaging/scripts/install-docker.sh"
    echo "или установите вручную: https://docs.docker.com/engine/install/"
    exit 1
fi

# --- адрес прослушивания ----------------------------------------------------
# Значения существующей установки важнее автодетекта: без --bind/--port
# (например, при обновлении проекта из панели) панель должна остаться на том
# же адресе/порту, а не переехать на LAN-адрес из split.env.
env_value() {
    local key="$1" file="$2" line
    line=$(grep -E "^${key}=" "$file" 2>/dev/null | tail -n1) || return 0
    line=${line#*=}
    line=$(printf '%s' "$line" | tr -d "\"'" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    printf '%s' "$line"
}

if [ -r "$DIR/.env" ]; then
    if [ -z "$BIND" ]; then
        BIND=$(env_value WEB_BIND "$DIR/.env")
    fi
    if [ "$PORT_EXPLICIT" = 0 ]; then
        saved_port=$(env_value WEB_PORT "$DIR/.env")
        [ -n "$saved_port" ] && PORT="$saved_port"
    fi
fi

# split.env создаёт роутерная часть (install.sh install). Панель часто ставят
# раньше, поэтому интерфейс определяем сами, а не падаем в 192.168.1.1.
lan_if_from_addr() {
    # первый приватный адрес не на WAN-интерфейсе
    WAN_IF=$(ip route show default 2>/dev/null | head -n1 \
        | grep -oE 'dev [a-z0-9@.]+' | awk '{print $2}')
    ip -o -4 addr show 2>/dev/null | grep -v " ${WAN_IF:-none} " \
        | awk '$4 ~ /^192\.168\./ {print $2; exit}'
}

if [ -z "$BIND" ]; then
    # значение может содержать inline-комментарий: "enp3s0  # LAN"
    LAN_IF=$(grep -E '^LAN_IF=' /etc/smart-dpi-vpn/split.env 2>/dev/null \
        | cut -d= -f2 | cut -d'#' -f1 | tr -d ' ')
    if [ -n "${LAN_IF:-}" ]; then
        BIND=$(ip -4 -o addr show dev "$LAN_IF" 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
    else
        LAN_IF=$(lan_if_from_addr)
        if [ -z "${LAN_IF:-}" ]; then
            LAN_IF=$(ip -o -4 addr show 2>/dev/null \
                | grep -v " ${WAN_IF:-none} " \
                | awk '$4 ~ /^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.)/ {print $2; exit}')
        fi
        if [ -n "${LAN_IF:-}" ]; then
            BIND=$(ip -4 -o addr show dev "$LAN_IF" 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
            echo "[!] /etc/smart-dpi-vpn/split.env не найден — LAN-интерфейс определён как $LAN_IF." >&2
            echo "[!] Если это неверно, задайте явно: --bind <IP> (роутерную часть лучше ставить первой)." >&2
        fi
    fi
fi
[ -n "${BIND:-}" ] || BIND=192.168.1.1

if [ -z "$SOURCE" ]; then
    [ -f "$DEFAULT_SOURCE/Dockerfile" ] && SOURCE="$DEFAULT_SOURCE"
fi
if [ -z "$IMAGE_TAR" ] && [ -z "$SOURCE" ]; then
    echo "нет исходников (Dockerfile) и не задан --image-tar"
    exit 1
fi

echo "Панель: $BIND:$PORT  →  $DIR"
[ "$YES" = 1 ] || { read -r -p "Продолжить? [y/N] " a; case "$a" in y|Y|yes|да|д) ;; *) echo отменено; exit 1 ;; esac; }

# --- пароль ----------------------------------------------------------------
# Панель отдаёт приоритет auth.json, поэтому:
#  - без --password переиспользуем действующий пароль из auth.json;
#  - с --password обновляем и auth.json, иначе панель его проигнорирует.
DATA_ROOT="${ZAPRET_DATA_ROOT:-/var/lib/zapret2}"
AUTH_JSON="$DATA_ROOT/managed/auth.json"
REUSED=0
EXPLICIT=0
AUTH_UPDATED=0

if [ -z "$PASSWORD" ] && [ -r "$AUTH_JSON" ]; then
    PASSWORD=$(python3 - "$AUTH_JSON" "$WEB_USER" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
user = data.get("user")
if isinstance(user, str) and user.strip() and user.strip() != sys.argv[2]:
    sys.exit(0)
password = data.get("password")
if isinstance(password, str):
    print(password, end="")
PY
)
    [ -n "$PASSWORD" ] && REUSED=1
fi

if [ -z "$PASSWORD" ]; then
    PASSWORD=$(head -c 64 /dev/urandom | tr -dc 'A-Za-z0-9' | head -c 24)
    GENERATED=1
else
    GENERATED=0
    [ "$REUSED" = 1 ] || EXPLICIT=1
fi

if [ "$EXPLICIT" = 1 ]; then
    # Старый пароль из auth.json (REUSED) не ломаем — его можно сменить в панели.
    if (( ${#PASSWORD} < 12 || ${#PASSWORD} > 128 )); then
        echo "Пароль должен быть от 12 до 128 символов" >&2
        exit 1
    fi
fi

if [ "$EXPLICIT" = 1 ] && [ -f "$AUTH_JSON" ]; then
    python3 - "$AUTH_JSON" "$WEB_USER" "$PASSWORD" <<'PY'
import datetime, json, sys
path, user, password = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception:
    data = {}
data["user"] = user
data["password"] = password
data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY
    chmod 600 "$AUTH_JSON"
    AUTH_UPDATED=1
fi

install -d -m 700 /var/lib/smart-dpi-vpn /var/backups/smart-dpi-vpn
chmod 700 /var/lib/smart-dpi-vpn /var/backups/smart-dpi-vpn 2>/dev/null || true
install -d -m 0755 /var/lib/smart-dpi-vpn/vpn
[ -e /var/lib/smart-dpi-vpn/vpn/vpn.lock ] || \
    install -m 0644 /dev/null /var/lib/smart-dpi-vpn/vpn/vpn.lock
mkdir -p "$DIR/secrets"
printf '%s' "$PASSWORD" > "$DIR/secrets/web_password"
chmod 600 "$DIR/secrets/web_password"

# --- TLS (опционально) ------------------------------------------------------
TLS_CERT=""
TLS_KEY=""
if [ -n "$TLS_CERT_IN" ] || [ -n "$TLS_KEY_IN" ]; then
    [ -n "$TLS_CERT_IN" ] && [ -n "$TLS_KEY_IN" ] \
        || { echo "Нужно задать оба: --tls-cert и --tls-key"; exit 1; }
    [ -r "$TLS_CERT_IN" ] || { echo "нет файла сертификата: $TLS_CERT_IN"; exit 1; }
    [ -r "$TLS_KEY_IN" ] || { echo "нет файла ключа: $TLS_KEY_IN"; exit 1; }
    mkdir -p "$DIR/certs"
    install -m 644 "$TLS_CERT_IN" "$DIR/certs/server.crt" || exit 1
    install -m 600 "$TLS_KEY_IN" "$DIR/certs/server.key" || exit 1
    TLS_CERT=/certs/server.crt
    TLS_KEY=/certs/server.key
elif [ -r "$DIR/.env" ]; then
    # При обновлении сохраняем ранее настроенный TLS из .env.
    TLS_CERT=$(env_value WEB_TLS_CERT "$DIR/.env")
    TLS_KEY=$(env_value WEB_TLS_KEY "$DIR/.env")
fi

# --- compose и .env ---------------------------------------------------------
if [ -n "$SOURCE" ]; then
    cp "$SOURCE/docker-compose.yml" "$DIR/docker-compose.yml"
fi

INSTALL_SH=/root/smart-dpi-vpn/packaging/install.sh
if [ -n "$SOURCE" ] && [ -f "$SOURCE/packaging/install.sh" ]; then
    INSTALL_SH="$SOURCE/packaging/install.sh"
fi

# Ревизия: git-хэш из клона, иначе — из файла REVISION (его подставляет
# `git archive` через export-subst, т.к. на роутере исходники без .git).
detect_revision() {
    local rev=""
    if [ -d "$SOURCE/.git" ]; then
        rev=$(git -C "$SOURCE" rev-parse --short HEAD 2>/dev/null || true)
    fi
    if [ -z "$rev" ] && [ -r "$SOURCE/REVISION" ]; then
        rev=$(head -n1 "$SOURCE/REVISION" | tr -d '[:space:]')
        case "$rev" in
            ""|*'$Format'*) rev="" ;;
        esac
    fi
    printf '%s' "${rev:-unknown}"
}
if [ -z "${APP_REVISION:-}" ]; then
    APP_REVISION=$(detect_revision)
fi

AGENT_SOCKET=${HOST_AGENT_SOCKET:-/run/sdv-agent/agent.sock}
if [ ! -S "$AGENT_SOCKET" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now smart-dpi-agent.service >/dev/null 2>&1 || true
    sleep 0.5
fi
if [ ! -S "$AGENT_SOCKET" ]; then
    echo "host-agent не запущен ($AGENT_SOCKET)." >&2
    echo "Сначала выполните: sudo bash packaging/install.sh install" >&2
    exit 1
fi

cat > "$DIR/.env" <<EOF
APP_REVISION=${APP_REVISION:-unknown}
TARGET_PLATFORM=linux/amd64
IMAGE_NAME=$IMAGE
CONTAINER_NAME=smart-dpi-vpn
COMPOSE_PROJECT_NAME=smart-dpi-vpn
INSTALL_DIR=$DIR
WEB_BIND=$BIND
WEB_PORT=$PORT
WEB_USER=$WEB_USER
WEB_PASSWORD=
WEB_PASSWORD_FILE=/run/secrets/web_password
WEB_TLS_CERT=$TLS_CERT
WEB_TLS_KEY=$TLS_KEY
CONTROL_MODE=agent
HOST_AGENT_SOCKET=$AGENT_SOCKET
CONTROL_TIMEOUT=20
ZAPRET_SERVICE=zapret2
ZAPRET_CONFIG_PATH=/host/opt/zapret2/config
ZAPRET_BIN=/opt/zapret2/nfq2/nfqws2
ZAPRET_DATA_ROOT=/var/lib/zapret2
ZAPRET_INSTALL_DIR=/opt/zapret2
ZAPRET_UPDATE_TIMEOUT=180
ZAPRET_BACKUP_ROOT=/host/var/backups/zapret2
SPLIT_INSTALL_SH=$INSTALL_SH
EOF
chmod 600 "$DIR/.env"

# --- образ -----------------------------------------------------------------
if [ -n "$IMAGE_TAR" ]; then
    [ -f "$IMAGE_TAR" ] || { echo "нет файла образа: $IMAGE_TAR"; exit 1; }
    echo "загружаем образ…"
    docker load -i "$IMAGE_TAR"
else
    [ -f "$SOURCE/Dockerfile" ] || { echo "в $SOURCE нет Dockerfile"; exit 1; }
    echo "собираем образ…"
    build_args=(--build-arg "APP_REVISION=${APP_REVISION}")
    # Зеркала/прокси для сетей с фильтрацией — пробрасываем из окружения.
    [ -n "${PIP_INDEX_URL:-}" ] && build_args+=(--build-arg "PIP_INDEX_URL=$PIP_INDEX_URL")
    [ -n "${PIP_EXTRA_INDEX_URL:-}" ] && build_args+=(--build-arg "PIP_EXTRA_INDEX_URL=$PIP_EXTRA_INDEX_URL")
    [ -n "${PIP_TRUSTED_HOST:-}" ] && build_args+=(--build-arg "PIP_TRUSTED_HOST=$PIP_TRUSTED_HOST")
    [ -n "${APT_MIRROR:-}" ] && build_args+=(--build-arg "APT_MIRROR=$APT_MIRROR")
    [ -n "${HTTPS_PROXY:-}" ] && build_args+=(--build-arg "HTTPS_PROXY=$HTTPS_PROXY")
    [ -n "${HTTP_PROXY:-}" ] && build_args+=(--build-arg "HTTP_PROXY=$HTTP_PROXY")
    [ -n "${NO_PROXY:-}" ] && build_args+=(--build-arg "NO_PROXY=$NO_PROXY")
    [ -n "$BUILD_NETWORK" ] && build_args+=(--network "$BUILD_NETWORK")
    docker build "${build_args[@]}" -t "$IMAGE" "$SOURCE" || { echo "сборка образа не удалась"; exit 1; }
fi

# --- остановить старый контейнер и выдать права non-root панели (10001) -----
cd "$DIR"
docker compose down --remove-orphans >/dev/null 2>&1 || true
PERM_SCRIPT="$SCRIPT_DIR/panel-permissions.sh"
[ -f "$PERM_SCRIPT" ] || PERM_SCRIPT=/usr/local/sbin/panel-permissions.sh
[ -f "$PERM_SCRIPT" ] || { echo "нет panel-permissions.sh (установите проект через install.sh)"; exit 1; }
PANEL_INSTALL_DIR="$DIR" PANEL_DATA_ROOT="$DATA_ROOT" \
    bash "$PERM_SCRIPT" || { echo "panel-permissions.sh завершился с ошибкой"; exit 1; }

# --- запуск ----------------------------------------------------------------
docker compose up -d --no-build || { echo "docker compose up не удался"; exit 1; }

PANEL_CONTAINER=$(grep -E '^CONTAINER_NAME=' "$DIR/.env" | cut -d= -f2)
echo -n "ждём готовности"
healthy=0
for i in $(seq 1 150); do
    state=$(docker inspect --format '{{.State.Health.Status}}' "$PANEL_CONTAINER" 2>/dev/null)
    [ "$state" = healthy ] && { healthy=1; echo " — healthy"; break; }
    echo -n "."
    sleep 2
done
echo
if [ "$healthy" != 1 ]; then
    echo "ОШИБКА: панель не стала healthy за 300 с (state=${state:-unknown})" >&2
    docker logs --tail 40 "$PANEL_CONTAINER" >&2 2>/dev/null || true
    exit 1
fi

scheme=http
[ -n "$TLS_CERT" ] && scheme=https
echo
echo "Готово."
echo "  URL:      $scheme://$BIND:$PORT"
echo "  логин:    $WEB_USER"
if [ "$REUSED" = 1 ]; then
    echo "  пароль:   (действующий из auth.json, не менялся)"
elif [ "$AUTH_UPDATED" = 1 ]; then
    echo "  пароль:   задан вами   (auth.json и $DIR/secrets/web_password)"
elif [ "$GENERATED" = 1 ]; then
    echo "  пароль:   $PASSWORD   (сохранён в $DIR/secrets/web_password)"
else
    echo "  пароль:   задан вами   ($DIR/secrets/web_password)"
fi

# --- защита от доступа с WAN -------------------------------------------------
# Docker DNAT опубликованного порта идёт мимо INPUT: закрываем порт панели на
# WAN-интерфейсе (правило /etc/nftables.d/15-sddpi-guard.nft).
if [ -f "$SCRIPT_DIR/panel-guard.sh" ]; then
    bash "$SCRIPT_DIR/panel-guard.sh" apply \
        || echo "[!] panel-guard: не удалось закрыть порт панели с WAN — проверьте panel-guard.sh apply вручную" >&2
fi


