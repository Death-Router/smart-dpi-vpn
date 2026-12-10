#!/bin/bash
# install-zapret2: установка zapret2 (bol-van) из GitHub на чистую машину.
# Ставит бинарники, минимальный конфиг и systemd-юнит.
# Стратегии потом настраиваются в панели (пресеты) или через install_easy.sh.
#
#   sudo packaging/scripts/install-zapret2.sh [--yes] [--ref master]
#   sudo packaging/scripts/install-zapret2.sh --archive /path/zapret2.zip
set -u
DEST=${ZAPRET_DIR:-/opt/zapret2}
REF=${REF:-master}
ARCHIVE=""
YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --yes|-y) YES=1 ;;
        --ref) REF="$2"; shift ;;
        --dir) DEST="$2"; shift ;;
        --archive) ARCHIVE="$2"; shift ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "неизвестный аргумент: $1"; exit 1 ;;
    esac
    shift
done

[ "$(id -u)" = 0 ] || { echo "нужен root (sudo)"; exit 1; }

if [ -x "$DEST/nfq2/nfqws2" ]; then
    echo "zapret2 уже установлен в $DEST"
    systemctl is-active --quiet zapret2 && echo "сервис zapret2: активен" || echo "сервис zapret2: неактивен (systemctl start zapret2)"
    exit 0
fi

if [ "$YES" != 1 ]; then
    echo "Будет установлен zapret2 в $DEST (ref: $REF)."
    read -r -p "Продолжить? [y/N] " a
    case "$a" in y|Y|yes|да|д) ;; *) echo "отменено"; exit 1 ;; esac
fi

command -v apt-get >/dev/null || { echo "поддерживаются только Debian/Ubuntu"; exit 1; }
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl unzip git nftables iptables conntrack || true

if [ -n "$ARCHIVE" ]; then
    [ -f "$ARCHIVE" ] || { echo "нет файла: $ARCHIVE"; exit 1; }
    mkdir -p "$(dirname "$DEST")"
    rm -rf "$DEST"; mkdir -p "$DEST"
    case "$ARCHIVE" in
        *.zip) unzip -q "$ARCHIVE" -d "$DEST" ;;
        *.tar.gz|*.tgz) tar -xzf "$ARCHIVE" -C "$DEST" ;;
        *) echo "неизвестный формат архива (zip/tar.gz)"; exit 1 ;;
    esac
    # если архив с единственной папкой — поднимем её содержимое
    if [ ! -f "$DEST/install_bin.sh" ]; then
        inner=$(find "$DEST" -maxdepth 2 -name install_bin.sh | head -n1)
        [ -n "$inner" ] && DEST=$(dirname "$inner") && echo "используем $DEST"
    fi
else
    if [ -d "$DEST/.git" ]; then
        echo "обновляем существующий git-клон…"
        git -C "$DEST" fetch --depth 1 origin "$REF" && git -C "$DEST" reset --hard FETCH_HEAD
    else
        rm -rf "$DEST"
        git clone --depth 1 --branch "$REF" https://github.com/bol-van/zapret2 "$DEST"
    fi
fi

[ -x "$DEST/install_bin.sh" ] || { echo "в $DEST нет install_bin.sh — архив/клон некорректны"; exit 1; }
echo "устанавливаем бинарники…"
( cd "$DEST" && ./install_bin.sh )

if [ ! -f "$DEST/config" ]; then
    cp "$DEST/config.default" "$DEST/config"
    chmod 600 "$DEST/config"
    echo "создан $DEST/config из config.default (стратегии настроить в панели)"
fi

UNIT=/etc/systemd/system/zapret2.service
if [ ! -f "$UNIT" ]; then
    cat > "$UNIT" <<EOF
[Unit]
After=network-online.target
Wants=network-online.target

[Service]
Type=forking
Restart=no
TimeoutSec=30sec
IgnoreSIGPIPE=no
GuessMainPID=no
RemainAfterExit=no
ExecStart=$DEST/init.d/sysv/zapret2 start
ExecStop=$DEST/init.d/sysv/zapret2 stop

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    echo "создан юнит $UNIT"
fi

systemctl enable zapret2 >/dev/null 2>&1 || true
systemctl restart zapret2 || echo "предупреждение: zapret2 не стартовал (проверьте $DEST/config)"
sleep 1
systemctl is-active --quiet zapret2 && echo "zapret2 запущен" || echo "zapret2 НЕ активен — смотрите: journalctl -u zapret2 -n 50"
echo
echo "Дальше: настройте стратегии в панели (вкладка Zapret2 → Пресеты) или"
echo "запустите $DEST/install_easy.sh для ручной настройки."
