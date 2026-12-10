#!/bin/bash
# install-docker: Docker Engine + Compose v2 для панели управления.
#
#   sudo packaging/scripts/install-docker.sh [--yes]
set -u
YES=0
[ "${1:-}" = "--yes" ] && YES=1
[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    echo "Docker и Compose v2 уже установлены:"
    docker --version
    docker compose version
    exit 0
fi

if [ "$YES" != 1 ]; then
    echo "Будет установлен Docker Engine и Compose v2 (пакеты дистрибутива)."
    read -r -p "Продолжить? [y/N] " a
    case "$a" in y|Y|yes|да|д) ;; *) echo "отменено"; exit 1 ;; esac
fi

command -v apt-get >/dev/null || { echo "поддерживаются только Debian/Ubuntu"; exit 1; }
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl

# 1) пробуем пакеты дистрибутива (проще и без внешних репозиториев)
apt-get install -y docker.io docker-compose-v2 2>/dev/null \
  || apt-get install -y docker.io 2>/dev/null || true

# 2) если compose v2 всё ещё нет — официальный скрипт Docker
if ! docker compose version >/dev/null 2>&1; then
    echo "compose v2 не найден в пакетах — используем get.docker.com"
    curl -fsSL https://get.docker.com | sh || {
        echo "не удалось установить Docker автоматически."
        echo "Инструкция: https://docs.docker.com/engine/install/"
        exit 1
    }
fi

systemctl enable --now docker
docker --version
docker compose version
echo "готово."
