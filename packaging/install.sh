#!/bin/bash
# smart-dpi-vpn: установка/удаление/управление.
# Солянка: zapret2 (дурение DPI) + AmneziaWG-туннель + smart-vpn
# (в VPN уходит только недоступное напрямую) + TSPU-детектор + DoT-DNS.
#
# Действия:
#   install.sh doctor      — проверка готовности машины (ничего не меняет)
#   install.sh deps        — установить базовые пакеты (apt)
#   install.sh zapret2     — установить zapret2 из GitHub/архива
#   install.sh amneziawg   — установить awg/awg-quick/amneziawg-go
#   install.sh vless       — установить движок VLESS-транспорта (sing-box)
#   install.sh docker      — установить Docker + Compose v2
#   install.sh panel       — развернуть панель в Docker
#   install.sh install     — установить/обновить роутерную часть
#   install.sh uninstall   — удалить всё (SmartDNS снимается, DNS возвращается
#                             из снапшота; --keep-dns оставлен для совместимости)
#   install.sh stop        — остановить (туннель и таймеры, конфиги на месте)
#   install.sh start       — запустить обратно
#   install.sh status      — состояние
#   install.sh check       — самодиагностика (PASS/FAIL)
#
# Переменные окружения (перекрывают автодетект):
#   WAN_IF, LAN_IF, WAN_GW, LAN_NET, YES=1 (не спрашивать)
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
F="$DIR/files"
B="$DIR/bin"
ENV_DST=/etc/smart-dpi-vpn/split.env
BAK_ROOT=/var/backups/smart-dpi-vpn
YES=${YES:-0}

log()  { echo -e "\e[1;32m[*]\e[0m $*"; }
warn() { echo -e "\e[1;33m[!]\e[0m $*" >&2; }
die()  { echo -e "\e[1;31m[x]\e[0m $*" >&2; exit 1; }

require_root() { [ "$(id -u)" = 0 ] || die "запустите от root"; }

detect() {
    WAN_IF=${WAN_IF:-$(ip route show default 2>/dev/null | head -n1 | grep -oE "dev [a-z0-9@.]+" | awk '{print $2}')}
    WAN_GW=${WAN_GW:-$(ip route show default 2>/dev/null | head -n1 | grep -oE "via [0-9.]+" | awk '{print $2}')}
    [ -n "${WAN_IF:-}" ] || die "не смог определить WAN-интерфейс (задайте WAN_IF=...)"
    # PPPoE/point-to-point (ppp0) живёт без шлюза: маршрут default dev ppp0.
    if [ -z "${WAN_GW:-}" ] && [[ "${WAN_IF}" != ppp* ]]; then
        die "не смог определить шлюз (задайте WAN_GW=...; для PPPoE WAN_IF=ppp0 может быть без шлюза)"
    fi
    LAN_IF=${LAN_IF:-$(ip -o -4 addr show 2>/dev/null | grep -v "$WAN_IF" \
        | awk '$4 ~ /^192\.168\./ {print $2; exit}')}
    [ -n "${LAN_IF:-}" ] || LAN_IF=$(ip -o -4 addr show 2>/dev/null | grep -v "$WAN_IF" \
        | awk '$4 ~ /^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.)/ {print $2; exit}')
    [ -n "${LAN_IF:-}" ] || die "не смог определить LAN-интерфейс (задайте LAN_IF=...)"
    LAN_NET=${LAN_NET:-$(ip route show dev "$LAN_IF" 2>/dev/null | awk '/scope link/{print $1; exit}')}
    [ -n "${LAN_NET:-}" ] || die "не смог определить подсеть LAN (задайте LAN_NET=...)"
}

confirm() {
    [ "$YES" = 1 ] && return 0
    read -r -p "$1 [y/N] " a
    case "$a" in y|Y|yes|д|Д|да) return 0;; *) return 1;; esac
}

snapshot() {
    local d="$BAK_ROOT/preinstall-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$d"
    cp -a /etc/dnsmasq.conf "$d/" 2>/dev/null
    cp -a /etc/systemd/resolved.conf "$d/" 2>/dev/null
    mkdir -p "$d/resolved.conf.d"; cp -a /etc/systemd/resolved.conf.d/*.conf "$d/resolved.conf.d/" 2>/dev/null
    cp -a /etc/smart-dns "$d/smart-dns" 2>/dev/null
    cp -a /etc/nftables.conf "$d/" 2>/dev/null
    cp -a /opt/zapret2/config "$d/zapret2.config" 2>/dev/null
    ls /etc/resolv.conf -l > "$d/resolv.conf.symlink" 2>/dev/null
    readlink -f /etc/resolv.conf > "$d/resolv.conf.target" 2>/dev/null
    echo "$d"
}

# Состояние Premium (ключ подписки vpn://, слоты, last-good): восстановлению
# без почты подписки не подлежит, поэтому при удалении переносим его в
# архив, а не удаляем. Каталоги перекрываемы — это нужно тестам.
PREMIUM_ETC_DIR=${PREMIUM_ETC_DIR:-/etc/smart-dpi-vpn/premium}
PREMIUM_VAR_DIR=${PREMIUM_VAR_DIR:-/var/lib/smart-dpi-vpn/premium}

backup_premium_state() {
    local bak="$1"
    [ -d "$PREMIUM_ETC_DIR" ] || [ -d "$PREMIUM_VAR_DIR" ] || return 1
    mkdir -p "$bak" || return 1
    [ -d "$PREMIUM_ETC_DIR" ] && mv "$PREMIUM_ETC_DIR" "$bak/etc-premium" 2>/dev/null
    [ -d "$PREMIUM_VAR_DIR" ] && mv "$PREMIUM_VAR_DIR" "$bak/var-lib-premium" 2>/dev/null
    return 0
}

# ---------------------------------------------------------------- install
do_install() {
    require_root
    bash "$DIR/scripts/migrate-legacy-paths.sh"
    detect
    if [ -n "${WAN_GW:-}" ]; then
        log "сеть: WAN=$WAN_IF (GW $WAN_GW) · LAN=$LAN_IF ($LAN_NET)"
    else
        log "сеть: WAN=$WAN_IF (point-to-point/PPPoE, без шлюза) · LAN=$LAN_IF ($LAN_NET)"
    fi
    if [ -x "$DIR/scripts/preflight.sh" ]; then
        bash "$DIR/scripts/preflight.sh" || warn "есть незакрытые пункты preflight — установка продолжится"
    fi
    confirm "Устанавливать?" || die "отменено"

    for p in nft curl conntrack iptables dig dnsmasq; do
        command -v "$p" >/dev/null || die "нет зависимости: $p (apt install $p)"
    done
    [ -f /etc/dnsmasq.conf ] || die "нет /etc/dnsmasq.conf — поставьте dnsmasq или настройте DNS вручную"
    [ -d /opt/zapret2 ] || warn "нет /opt/zapret2 — интеграция с дурением будет пропущена"
    [ -x /usr/bin/awg ] || warn "нет awg/awg-quick — туннель не поднимется без них"

    log "снапшот доустановочного состояния…"
    snapshot >/dev/null

    log "split.env"
    mkdir -p /etc/smart-dpi-vpn
    [ -f "$ENV_DST" ] && cp -a "$ENV_DST" "$BAK_ROOT/split.env.$(date +%Y%m%d-%H%M%S)" 2>/dev/null
    cat > "$ENV_DST" <<EOF
# Сгенерировано smart-dpi-vpn install.sh $(date)
WAN_IF=$WAN_IF
LAN_IF=$LAN_IF
WAN_GW=$WAN_GW
LAN_NET=$LAN_NET
EOF

    log "скрипты и юниты"
    install -m 0755 "$F/awg-hook.sh"       /usr/local/sbin/awg-hook.sh
    install -m 0755 "$F/awg-prestart.sh"   /usr/local/sbin/awg-prestart.sh
    install -m 0755 "$F/awg-split-reload.sh" /usr/local/sbin/awg-split-reload.sh
    install -m 0755 "$DIR/scripts/ensure-main-forward.sh" /usr/local/sbin/ensure-main-forward.sh
    install -m 0755 "$DIR/scripts/reload-nftables.sh" /usr/local/sbin/reload-nftables.sh
    install -m 0755 "$DIR/scripts/zapret2-excludes.sh" /usr/local/sbin/zapret2-excludes.sh
    install -m 0755 "$DIR/scripts/vless-switch.sh" /usr/local/sbin/vless-switch.sh
    install -m 0755 "$DIR/scripts/vless-off.sh" /usr/local/sbin/vless-off.sh
    install -m 0755 "$DIR/scripts/vless-tool.py" /usr/local/sbin/vless-tool.py
    install -m 0644 "$DIR/scripts/sdv_vless_parse.py" /usr/local/sbin/sdv_vless_parse.py
    install -m 0755 "$DIR/scripts/dns-monitor.py" /usr/local/sbin/dns-monitor.py
    install -m 0755 "$DIR/scripts/dns-config.py" /usr/local/sbin/dns-config.py
    install -m 0644 "$DIR/scripts/sdv_dns_protocol.py" /usr/local/sbin/sdv_dns_protocol.py
    install -m 0644 "$DIR/scripts/sdv_dns_stamps.py" /usr/local/sbin/sdv_dns_stamps.py
    install -m 0755 "$DIR/scripts/vless-exit-geo.sh" /usr/local/sbin/vless-exit-geo.sh
    # нужен панели для обновления движка VLESS (кнопка «Обновления» → VLESS)
    install -m 0755 "$DIR/scripts/install-vless.sh" /usr/local/sbin/install-vless.sh
    install -m 0755 "$DIR/scripts/install-smartdns.sh" /usr/local/sbin/install-smartdns.sh
    install -m 0755 "$F/vless-route-up.sh" /usr/local/sbin/vless-route-up.sh
    install -m 0755 "$DIR/scripts/awg-probe.sh" /usr/local/sbin/awg-probe.sh
    install -m 0755 "$DIR/scripts/awg-update.sh" /usr/local/sbin/awg-update.sh
    install -m 0755 "$DIR/scripts/update-project.sh" /usr/local/sbin/update-project.sh
    install -m 0755 "$DIR/scripts/migrate-legacy-paths.sh" /usr/local/sbin/migrate-legacy-paths.sh
    install -m 0755 "$DIR/scripts/patch-awg-quick.sh" /usr/local/sbin/patch-awg-quick.sh
    install -m 0755 "$DIR/scripts/panel-guard.sh" /usr/local/sbin/panel-guard.sh
    install -m 0755 "$DIR/scripts/prune-old-backups.sh" /usr/local/sbin/prune-old-backups.sh
    # шаблон настроек сборки панели (зеркала/прокси); пользовательский не затираем
    install -d -m 0755 /etc/default
    if [ ! -f /etc/default/smart-dpi-update ]; then
        install -m 0600 "$F/smart-dpi-update.env" /etc/default/smart-dpi-update
    fi
    # прототип прозрачного retry: юнит ставится ВЫКЛЮЧЕННЫМ, перехват не включается
    install -m 0644 "$DIR/../tools/vpn-common/sdv_host_common.py" /usr/local/sbin/sdv_host_common.py
    install -m 0755 "$DIR/../tools/retry-relay/retry_relay.py" /usr/local/sbin/retry-relay.py
    install -m 0755 "$DIR/scripts/retry-relay-nft.sh" /usr/local/sbin/retry-relay-nft.sh
    install -m 0755 "$DIR/scripts/retry-relay-watchdog.sh" /usr/local/sbin/retry-relay-watchdog.sh
    install -m 0755 "$DIR/scripts/retry-relay-run.sh" /usr/local/sbin/retry-relay-run.sh
    install -m 0755 "$DIR/../tools/vpn-core/vpn_core.py" /usr/local/sbin/vpn-core.py
    install -m 0755 "$DIR/../tools/vpn-dns-proxy/vpn_dns_proxy.py" /usr/local/sbin/vpn-dns-proxy.py
    install -m 0755 "$DIR/scripts/vpn-policy-ctl.sh" /usr/local/sbin/vpn-policy-ctl.sh
    install -m 0755 "$DIR/scripts/vpn-restore-internet.sh" /usr/local/sbin/vpn-restore-internet.sh
    install -m 0755 "$DIR/../tools/host-agent/sdv_host_agent.py" /usr/local/sbin/sdv_host_agent.py
    # настройки VPN-ядра: не перезаписываем существующие (fail_policy/dns_mode)
    install -d -m 0755 /var/lib/smart-dpi-vpn/vpn
    [ -e /var/lib/smart-dpi-vpn/vpn/state.json.lock ] || \
        install -m 0644 /dev/null /var/lib/smart-dpi-vpn/vpn/state.json.lock
    # транспорт-маркер (awg|vless) перенесён из удалённого premium-каталога
    if [ -f /var/lib/smart-dpi-vpn/premium/transport ] && [ ! -f /var/lib/smart-dpi-vpn/vpn/transport ]; then
        install -m 0600 /var/lib/smart-dpi-vpn/premium/transport /var/lib/smart-dpi-vpn/vpn/transport
    fi
    if backup_premium_state "/var/backups/smart-dpi-vpn/premium.$(date +%Y%m%d-%H%M%S)"; then
        log "Amnezia Premium выведена: старое состояние перенесено в архив"
    fi
    [ -f /var/lib/smart-dpi-vpn/vpn/settings.json ] || \
        install -m 0644 "$F/vpn-settings.json" /var/lib/smart-dpi-vpn/vpn/settings.json
    # Не перезаписываем ручной список при обновлении: он импортируется в SQLite (schema v10).
    [ -f /etc/smart-dpi-vpn/hopeless.txt ] || install -m 0600 "$F/hopeless.txt" /etc/smart-dpi-vpn/hopeless.txt
    install -d -m 0755 /etc/dnsmasq.d
    install -m 0644 "$F/dnsmasq-vpn-core.conf" /etc/dnsmasq.d/zz-vpn-core-l4.conf
    install -m 0644 "$F/amneziawg.service" \
                  "$F/vless-client.service" "$F/retry-relay.service" \
                  "$F/retry-relay-watchdog.service" "$F/retry-relay-watchdog.timer" \
                  "$F/vpn-core.service" "$F/vpn-core.timer" \
                  "$F/vpn-dns-proxy.service" "$F/smart-dns.service" \
                  "$F/smart-dpi-agent.service" \
                  /etc/systemd/system/
    # журнал не должен расти бесконечно: лимит systemd-journald и порог
    # ротации /var/log/syslog (logrotate запускается ежедневным таймером)
    install -d -m 0755 /etc/systemd/journald.conf.d
    install -m 0644 "$F/journald-smart-dpi.conf" \
        /etc/systemd/journald.conf.d/99-smart-dpi.conf
    if [ -f /etc/logrotate.d/rsyslog ] && ! grep -q 'maxsize' /etc/logrotate.d/rsyslog; then
        sed -i 's/^\([[:space:]]*\)rotate 4[[:space:]]*$/\1maxsize 50M\n\1rotate 4/' \
            /etc/logrotate.d/rsyslog
    fi
    systemctl restart systemd-journald 2>/dev/null || true

    log "бинарники (awg, awg-quick, amneziawg-go)"
    if [ "$(uname -m)" = "x86_64" ]; then
        # Не перезаписываем уже установленные бинарники: их могли обновить
        # через панель («Обновления» → AmneziaWG) до версии новее бандла.
        # Явная установка/обновление — `install.sh amneziawg` или панель.
        if [ -x /usr/bin/awg ] && [ -x /usr/bin/awg-quick ] && [ -x /usr/bin/amneziawg-go ]; then
            log "AWG уже установлен — оставляю текущие бинарники (обновление: панель или install.sh amneziawg)"
        else
            install -m 0755 "$B/awg" /usr/bin/awg 2>/dev/null || true
            install -m 0755 "$B/awg-quick" /usr/bin/awg-quick 2>/dev/null || true
            install -m 0755 "$B/amneziawg-go" /usr/bin/amneziawg-go 2>/dev/null || true
        fi
    else
        warn "архитектура $(uname -m): бандл только для x86_64"
    fi
    if [ -x /usr/bin/awg-quick ]; then
        bash "$DIR/scripts/patch-awg-quick.sh" /usr/bin/awg-quick || \
            warn "awg-quick: не удалось перевести путь конфига на /etc/smart-dpi-vpn/awg — проверьте вручную"
    fi
    if ! command -v awg >/dev/null 2>&1 || ! command -v amneziawg-go >/dev/null 2>&1; then
        log "доставляю AmneziaWG (сборка/скачивание)…"
        bash "$DIR/scripts/install-amneziawg.sh" --yes || \
            warn "AmneziaWG не установлен — запустите: packaging/scripts/install-amneziawg.sh"
    fi
    if [ -x /opt/sing-box/sing-box ]; then
        log "VLESS: движок sing-box на месте"
    else
        warn "VLESS-движок не установлен: sudo packaging/install.sh vless (нужен только для VLESS-транспорта)"
    fi
    if [ ! -x /opt/smartdns/smartdns ]; then
        log "SmartDNS: ставлю движок DNS (Release48.5)…"
        bash "$DIR/scripts/install-smartdns.sh" || \
            warn "SmartDNS не установлен — DNS останется на старой цепочке resolved/DoT"
    else
        log "SmartDNS: движок уже установлен"
    fi

    log "nftables: table inet awg_split (маркировка+FORWARD+NAT)"
    install -m 0644 "$F/30-awg-split.nft.template" /etc/nftables.d/30-awg-split.nft 2>/dev/null \
        || { mkdir -p /etc/nftables.d; install -m 0644 "$F/30-awg-split.nft.template" /etc/nftables.d/30-awg-split.nft; }
    sed -i "s|@WAN_IF@|$WAN_IF|g; s|@LAN_IF@|$LAN_IF|g; s|@LAN_NET@|$LAN_NET|g" \
        /etc/nftables.d/30-awg-split.nft
    # nft >= 1.0.7: destroy в начале делает и холодную загрузку, и
    # `systemctl reload nftables` идемпотентными (иначе правила дописываются).
    if ! head -n1 /etc/nftables.d/30-awg-split.nft | grep -q '^destroy table inet awg_split'; then
        nft_ver=$(nft --version 2>/dev/null | awk '{print $3}' | sed 's/^v//')
        if [ -n "$nft_ver" ] && \
           [ "$(printf '%s\n' 1.0.7 "$nft_ver" | sort -V | head -n1)" = "1.0.7" ]; then
            sed -i '1i destroy table inet awg_split' /etc/nftables.d/30-awg-split.nft
        else
            warn "nft < 1.0.7: после 'systemctl reload nftables' запустите awg-split-reload.sh (иначе правила продублируются)"
        fi
    fi
    if [ -f /etc/nftables.conf ] && ! grep -qE '^[[:space:]]*include[[:space:]]+"/etc/nftables.d/\*\.nft"' /etc/nftables.conf; then
        cp -a /etc/nftables.conf "$BAK_ROOT/nftables.conf.$(date +%Y%m%d-%H%M%S)"
        printf '\ninclude "/etc/nftables.d/*.nft"\n' >> /etc/nftables.conf
        log "nftables.conf: добавлен include /etc/nftables.d/*.nft (awg_split переживёт перезагрузку)"
    fi
    /usr/local/sbin/awg-split-reload.sh || die "nft: не применился шаблон"
    bash "$DIR/scripts/ensure-main-forward.sh" "$LAN_IF" "$BAK_ROOT" || \
        warn "не удалось добавить LAN→awg0 в основной FORWARD"
    /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" "$BAK_ROOT" --prune-config || true
    # Правила LAN↔awg0 живут только в runtime; после загрузки/рестарта
    # nftables их возвращает ExecStartPost (и awg-hook при подъёме туннеля).
    install -d -m 0755 /etc/systemd/system/nftables.service.d
    printf '[Service]\nExecStartPost=/usr/local/sbin/ensure-main-forward.sh %s\nExecReload=\nExecReload=/usr/local/sbin/reload-nftables.sh\n' "$LAN_IF" \
        > /etc/systemd/system/nftables.service.d/30-awg-forward.conf
    chmod 0644 /etc/systemd/system/nftables.service.d/30-awg-forward.conf
    systemctl daemon-reload

    log "DNS: цепочка DoT (dnsmasq -> resolved -> TLS:853)"
    cp -a /etc/dnsmasq.conf "$BAK_ROOT/dnsmasq.conf.$(date +%Y%m%d-%H%M%S)"
    grep -q "^bind-interfaces" /etc/dnsmasq.conf || echo "bind-interfaces" >> /etc/dnsmasq.conf
    grep -q "^no-resolv"       /etc/dnsmasq.conf || echo "no-resolv"       >> /etc/dnsmasq.conf
    grep -q "^server=127.0.0.53" /etc/dnsmasq.conf || echo "server=127.0.0.53" >> /etc/dnsmasq.conf
    sed -i "/^server=1\.1\.1\.1$/d; /^server=8\.8\.8\.8$/d" /etc/dnsmasq.conf
    cp -a /etc/systemd/resolved.conf "$BAK_ROOT/resolved.conf.$(date +%Y%m%d-%H%M%S)"
    sed -i "s/^#\?DNSOverTLS=.*/DNSOverTLS=yes/" /etc/systemd/resolved.conf
    grep -q "^DNSOverTLS=" /etc/systemd/resolved.conf || echo "DNSOverTLS=yes" >> /etc/systemd/resolved.conf
    mkdir -p /etc/systemd/resolved.conf.d
    if [ -f /etc/systemd/resolved.conf.d/disable-stub.conf ]; then
        cp -a /etc/systemd/resolved.conf.d/disable-stub.conf "$BAK_ROOT/"
        sed -i "s/^DNSStubListener=.*/DNSStubListener=yes/" /etc/systemd/resolved.conf.d/disable-stub.conf
    fi
    ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
    systemctl restart dnsmasq systemd-resolved

    if [ -d /opt/zapret2 ]; then
        if systemctl list-unit-files 2>/dev/null | grep -q "^zapret2.service"; then
            log "порядок systemd: zapret2 после nftables + исключения после старта"
            mkdir -p /etc/systemd/system/zapret2.service.d
            printf '[Unit]\nAfter=nftables.service\nWants=nftables.service\n' > /etc/systemd/system/zapret2.service.d/10-after-nftables.conf
            install -m 0644 "$F/zapret2-excludes.dropin.conf" /etc/systemd/system/zapret2.service.d/20-excludes.conf
            systemctl daemon-reload
        fi
        if [ -f /etc/nftables.conf ] && grep -qE '^[[:space:]]*flush[[:space:]]+ruleset' /etc/nftables.conf; then
            warn "в /etc/nftables.conf есть 'flush ruleset' — при reload он стирает таблицу zapret2 (nozapret опустеет). Уберите строку."
        fi
        log "zapret2: IPSET_HOOK (endpoint и Telegram вне дурения)"
        install -m 0755 "$F/zapret2.ipset.hook" /etc/zapret2.ipset.hook
        cp -a /opt/zapret2/config "$BAK_ROOT/zapret2.config.$(date +%Y%m%d-%H%M%S)"
        /usr/local/sbin/zapret2-excludes.sh 2>/dev/null || true
        grep -q "^IPSET_HOOK=" /opt/zapret2/config || \
            echo "IPSET_HOOK=\"/etc/zapret2.ipset.hook\"" >> /opt/zapret2/config
    else
        warn "zapret2 не найден — дурение не интегрировано (остальное работает)"
    fi

    log "серверы"
    install -d -m 700 /etc/smart-dpi-vpn/awg
    # миграция со старого пула: его скрипты и таймеры больше не нужны
    if ls /etc/smart-dpi-vpn/awg/servers/*.conf >/dev/null 2>&1; then
        warn "старый пул в /etc/smart-dpi-vpn/awg/servers не используется — перенесите в архив"
    fi
    systemctl disable --now vpn-probe.timer premium-refresh.timer 2>/dev/null || true
    rm -f /etc/systemd/system/vpn-probe.service /etc/systemd/system/vpn-probe.timer \
          /etc/systemd/system/premium-refresh.service /etc/systemd/system/premium-refresh.timer \
          /usr/local/sbin/awg-select.sh /usr/local/sbin/probe-servers.sh \
          /usr/local/sbin/pool-export.sh /usr/local/sbin/pool-import.sh
    # Amnezia Premium удалена: убираем старые скрипты (состояние — в архиве выше)
    rm -f /usr/local/sbin/premium-switch.sh /usr/local/sbin/premium-failover.sh \
          /usr/local/sbin/premium_fetch.py
    rm -f /var/lib/smart-dpi-vpn/ok-* /var/lib/smart-dpi-vpn/fail-*
    systemctl daemon-reload
    log "systemd"
    mkdir -p /etc/systemd/system/amneziawg.service.d
    install -m 0644 "$F/10-awg-prestart.conf" /etc/systemd/system/amneziawg.service.d/10-awg-prestart.conf
    # Docker при restart пересоздаёт свои цепочки и может снести наши метки —
    # после старта возвращаем таблицу awg_split и правила LAN↔awg0.
    if systemctl list-unit-files 2>/dev/null | grep -q "^docker.service"; then
        mkdir -p /etc/systemd/system/docker.service.d
        printf '[Service]\nExecStartPost=-/usr/local/sbin/awg-split-reload.sh\nExecStartPost=-/usr/local/sbin/ensure-main-forward.sh\n' \
            > /etc/systemd/system/docker.service.d/20-awg-split.conf
    fi
    systemctl daemon-reload
    # без enabled nftables awg_split не загрузится после ребута
    systemctl enable nftables >/dev/null 2>&1 || \
        warn "nftables.service не включён — таблица awg_split не загрузится после ребута"
    # старый TSPU-детектор (vpn-smart) выведен из эксплуатации: L4 перенесён в vpn-core
    systemctl stop vpn-smart.timer vpn-smart.service 2>/dev/null || true
    systemctl disable vpn-smart.timer vpn-smart.service 2>/dev/null || true
    rm -f /etc/systemd/system/vpn-smart.timer /etc/systemd/system/vpn-smart.service
    rm -f /usr/local/sbin/vpn-smart.sh; rm -rf /run/smart-dpi-vpn
    # сторож перехвата retry-relay: включён всегда, но инертен без
    # /var/lib/smart-dpi-vpn/retry-relay/intercept.enabled (см. retry-relay-nft.sh)
    systemctl enable retry-relay >/dev/null 2>&1 || true
    systemctl restart retry-relay 2>/dev/null || warn "retry-relay не стартовал"
    systemctl enable retry-relay-watchdog.timer >/dev/null 2>&1 || true
    systemctl start  retry-relay-watchdog.timer 2>/dev/null || true
    systemctl enable vpn-core.timer >/dev/null 2>&1 || true
    systemctl start  vpn-core.timer 2>/dev/null || true
    systemctl enable vpn-dns-proxy >/dev/null 2>&1 || true
    systemctl restart vpn-dns-proxy 2>/dev/null || warn "vpn-dns-proxy не стартовал"
    rm -rf /run/smart-dpi-vpn 2>/dev/null   # чистый старт состояния

    # Транспорт: awg (по умолчанию) или vless. В VLESS-режиме awg0 не
    # поднимаем — его PostUp перезаписал бы маршрут table 100 на awg0.
    transport=$(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)
    if [ "$transport" = vless ]; then
        systemctl disable amneziawg >/dev/null 2>&1 || true
        systemctl stop amneziawg 2>/dev/null || true
        # Пересобрать config.json из outbound.json новым vless-tool: в старых
        # конфигах не было явного DNS (sing-box не резолвил сервер без
        # systemd-resolved/link-DNS). outbound.json — источник истины.
        if [ -f /var/lib/smart-dpi-vpn/vless/outbound.json ] && [ -x /usr/local/sbin/vless-tool.py ]; then
            if python3 /usr/local/sbin/vless-tool.py build \
                --outbound-file /var/lib/smart-dpi-vpn/vless/outbound.json \
                --config /var/lib/smart-dpi-vpn/vless/config.json >/dev/null 2>&1; then
                log "VLESS: sing-box config.json пересобран (DNS SmartDNS явно)"
            else
                warn "VLESS: не удалось пересобрать config.json из outbound.json"
            fi
        fi
        if [ -f /var/lib/smart-dpi-vpn/vless/config.json ]; then
            systemctl enable vless-client >/dev/null 2>&1 || true
            systemctl start vless-client 2>/dev/null || warn "vless-client не стартовал"
            ip route replace default dev vless0 table 100 2>/dev/null || true
            ip rule show 2>/dev/null | grep -q 'fwmark 0x100/0x100 lookup 100' \
                || ip rule add pref 100 fwmark 0x100/0x100 lookup 100 2>/dev/null || true
            [ -x /usr/local/sbin/ensure-main-forward.sh ] && \
                /usr/local/sbin/ensure-main-forward.sh "$LAN_IF" "$BAK_ROOT" --iface vless0 || true
            log "транспорт VLESS: awg0 не поднимаю, маршрут vless0 восстановлен"
        else
            warn "transport=vless, но нет /var/lib/smart-dpi-vpn/vless/config.json — переключите VLESS в панели"
        fi
    elif [ -f /etc/smart-dpi-vpn/awg/awg0.conf ]; then
        systemctl enable amneziawg >/dev/null 2>&1
        systemctl start  amneziawg
    else
        warn "нет awg0.conf — выберите страну в панели (Smart VPN → Серверы)"
    fi
    log "host-agent (ограниченный RPC для контейнера панели)"
    systemctl enable smart-dpi-agent >/dev/null 2>&1 || true
    systemctl restart smart-dpi-agent 2>/dev/null || \
        warn "host-agent не стартовал - панель в режиме agent не сможет управлять хостом"
    # Панель публикуется через Docker DNAT мимо INPUT: закрываем её порт с WAN
    # (правило /etc/nftables.d/15-sddpi-guard.nft; если панели ещё нет — no-op).
    [ -x /usr/local/sbin/panel-guard.sh ] && /usr/local/sbin/panel-guard.sh apply || true

    if [ -x /opt/smartdns/smartdns ] && [ -f /etc/systemd/system/smart-dns.service ]; then
        log "DNS: SmartDNS (UDP/TCP/DoT/DoH/DoQ/DoH3), активный профиль из реестра"
        if /usr/bin/python3 /usr/local/sbin/dns-config.py init >/dev/null; then
            systemctl enable smart-dns >/dev/null 2>&1 || true
        else
            warn "SmartDNS не применён — оставляю цепочку dnsmasq→resolved→DoT"
        fi
    else
        warn "SmartDNS не установлен — используется прежняя цепочка dnsmasq→resolved→DoT"
    fi
    # Ограничить старые ручные/миграционные бэкапы; ошибки очистки не критичны.
    [ -x /usr/local/sbin/prune-old-backups.sh ] && \
        /usr/local/sbin/prune-old-backups.sh || true
    log "готово. Диагностика: $0 check"
}

# ------------------------------------------------------------- uninstall
do_uninstall() {
    require_root
    bash "$DIR/scripts/migrate-legacy-paths.sh"
    local keep_dns=${1:-}
    # топология нужна, чтобы снять правила LAN↔awg0 по точным именам
    # shellcheck disable=SC1091
    [ -r /etc/smart-dpi-vpn/split.env ] && . /etc/smart-dpi-vpn/split.env
    confirm "Удалить smart-dpi-vpn? (LAN вернётся на прямой+zapret)" || die "отменено"
    log "останавливаю"
    systemctl stop vpn-smart.timer amneziawg vless-client 2>/dev/null
    systemctl disable vpn-smart.timer amneziawg vless-client 2>/dev/null

    log "маршруты и nft"
    ip rule del pref 100 fwmark 0x100/0x100 lookup 100 2>/dev/null
    ip route flush table 100 2>/dev/null
    iptables -t mangle -D FORWARD -o awg0 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu 2>/dev/null
    # masq, добавленный хуком в пользовательскую цепочку (если была)
    if nft list chain ip router postrouting >/dev/null 2>&1; then
        nft -a list chain ip router postrouting 2>/dev/null | awk '/oifname "awg0"/{print $NF}' \
        | grep -oE "[0-9]+" | while read -r h; do nft delete rule ip router postrouting handle "$h" 2>/dev/null; done
    fi
    nft delete table inet awg_split 2>/dev/null
    rm -f /etc/nftables.d/30-awg-split.nft
    # правила LAN<->awg0: снимаем только свои (точные ifname), чужие
    # правила с awg0 в FORWARD/NAT не трогаем; заодно чистим legacy-строки,
    # которые старые версии дописывали в /etc/nftables.conf
    if [ -x /usr/local/sbin/ensure-main-forward.sh ]; then
        /usr/local/sbin/ensure-main-forward.sh "${LAN_IF:-}" "$BAK_ROOT" --remove || true
    fi
    rm -f /etc/systemd/system/nftables.service.d/30-awg-forward.conf
    systemctl daemon-reload 2>/dev/null || true

    log "zapret2: снимаю интеграцию"
    if [ -f /opt/zapret2/config ]; then
        cp -a /opt/zapret2/config "$BAK_ROOT/zapret2.config.$(date +%Y%m%d-%H%M%S)"
        sed -i "/^IPSET_HOOK=/d" /opt/zapret2/config
        rm -f /etc/zapret2.ipset.hook
        # наши элементы из nozapret (endpoint + подсети Telegram)
        if nft list set inet zapret2 nozapret >/dev/null 2>&1; then
            for ip in 91.105.192.0/23 91.108.0.0/16 95.161.64.0/20 149.154.160.0/20 185.76.151.0/24 \
                      "$(cat /var/lib/smart-dpi-vpn/endpoint 2>/dev/null)"; do
                [ -n "$ip" ] && nft delete element inet zapret2 nozapret { "$ip" } 2>/dev/null
            done
        fi
        systemctl restart zapret2 2>/dev/null
    fi

    log "файлы"
    systemctl disable --now retry-relay retry-relay-watchdog.timer retry-relay-watchdog.service \
        vpn-core.timer vpn-core.service vpn-dns-proxy.service smart-dns.service >/dev/null 2>&1 || true
    nft delete table inet retry_relay 2>/dev/null || true
    rm -f /usr/local/sbin/awg-hook.sh /usr/local/sbin/awg-prestart.sh \
          /usr/local/sbin/awg-split-reload.sh \
          /usr/local/sbin/vpn-smart.sh \
          /usr/local/sbin/premium-switch.sh /usr/local/sbin/premium-failover.sh \
          /usr/local/sbin/premium_fetch.py \
          /usr/local/sbin/ensure-main-forward.sh /usr/local/sbin/reload-nftables.sh \
          /usr/local/sbin/vless-switch.sh /usr/local/sbin/vless-off.sh \
          /usr/local/sbin/vless-tool.py /usr/local/sbin/vless-exit-geo.sh \
          /usr/local/sbin/awg-probe.sh /usr/local/sbin/awg-update.sh \
          /usr/local/sbin/install-vless.sh /usr/local/sbin/install-smartdns.sh \
          /usr/local/sbin/vless-route-up.sh \
          /usr/local/sbin/update-project.sh \
          /usr/local/sbin/retry-relay.py /usr/local/sbin/retry-relay-nft.sh \
          /usr/local/sbin/retry-relay-watchdog.sh /usr/local/sbin/retry-relay-run.sh \
          /usr/local/sbin/vpn-core.py \
          /usr/local/sbin/vpn-dns-proxy.py /usr/local/sbin/dns-config.py \
          /usr/local/sbin/vpn-policy-ctl.sh \
          /usr/local/sbin/vpn-restore-internet.sh \
          /usr/local/sbin/migrate-legacy-paths.sh \
          /usr/local/sbin/patch-awg-quick.sh \
          /usr/local/sbin/zapret2-excludes.sh
    rm -f /etc/systemd/system/vpn-smart.service /etc/systemd/system/vpn-smart.timer \
          /etc/systemd/system/amneziawg.service /etc/systemd/system/vless-client.service \
          /etc/systemd/system/retry-relay.service \
          /etc/systemd/system/retry-relay-watchdog.service \
          /etc/systemd/system/retry-relay-watchdog.timer \
          /etc/systemd/system/vpn-core.service /etc/systemd/system/vpn-core.timer
    rm -f /etc/systemd/system/vpn-dns-proxy.service /etc/systemd/system/smart-dns.service
    systemctl disable --now smart-dpi-agent.service >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/smart-dpi-agent.service /usr/local/sbin/sdv_host_agent.py
    rm -rf /run/sdv-agent
    rm -rf /etc/smart-dns
    rm -f /etc/systemd/resolved.conf.d/90-smart-dns.conf
    rm -f /etc/systemd/journald.conf.d/99-smart-dpi.conf
    rmdir /etc/systemd/journald.conf.d 2>/dev/null || true
    if [ -f /etc/logrotate.d/rsyslog ]; then
        sed -i '/^[[:space:]]*maxsize 50M[[:space:]]*$/d' /etc/logrotate.d/rsyslog
    fi
    systemctl restart systemd-journald 2>/dev/null || true
    rm -rf /var/lib/smart-dpi-vpn/retry-relay
    rm -f /etc/dnsmasq.d/zz-vpn-core-l4.conf
    rm -rf /etc/systemd/system/amneziawg.service.d
    # только свои drop-in'ы: в этом каталоге могут быть чужие правки zapret2
    rm -f /etc/systemd/system/zapret2.service.d/10-after-nftables.conf \
          /etc/systemd/system/zapret2.service.d/20-excludes.conf
    rmdir /etc/systemd/system/zapret2.service.d 2>/dev/null || true
    rm -f /etc/systemd/system/docker.service.d/20-awg-split.conf
    # состояние Premium не удаляем, а уносим в архив (как ключи ниже)
    local prem_bak; prem_bak="$BAK_ROOT/premium.$(date +%Y%m%d-%H%M%S)"
    backup_premium_state "$prem_bak" \
        && log "состояние Premium сохранено в $prem_bak (ключ vpn:// и слоты)"
    if [ -d /var/lib/smart-dpi-vpn/vless ]; then
        mv /var/lib/smart-dpi-vpn/vless "$BAK_ROOT/vless.$(date +%Y%m%d-%H%M%S)" 2>/dev/null \
            && log "состояние VLESS сохранено в $BAK_ROOT (удалите сами)"
    fi
    rm -f /etc/smart-dpi-vpn/hopeless.txt
    rm -f "$ENV_DST"
    rm -rf /run/smart-dpi-vpn

    log "ключи и конфиги туннеля"
    # SmartDNS удалён выше; drop-in убран, поэтому возвращаем прежний DNS
    # из снимка (или системный fallback), даже если передан --keep-dns.
    local snap; snap=$(ls -1d "$BAK_ROOT"/preinstall-* 2>/dev/null | tail -n1)
    if [ -n "$snap" ]; then
        log "DNS: возврат к доустановочному состоянию ($snap)"
        cp -a "$snap/dnsmasq.conf" /etc/dnsmasq.conf 2>/dev/null
        cp -a "$snap/resolved.conf" /etc/systemd/resolved.conf 2>/dev/null
        if [ -d "$snap/resolved.conf.d" ]; then cp -a "$snap/resolved.conf.d/." /etc/systemd/resolved.conf.d/ 2>/dev/null; fi
        local tgt; tgt=$(cat "$snap/resolv.conf.target" 2>/dev/null)
        [ -n "$tgt" ] && ln -sf "$tgt" /etc/resolv.conf
        systemctl restart dnsmasq systemd-resolved 2>/dev/null
    else
        warn "снапшота DNS нет — оставляю текущие настройки DNS"
    fi

    if [ -d /etc/smart-dpi-vpn/awg ]; then
        mv /etc/smart-dpi-vpn/awg "$BAK_ROOT/amneziawg.keys.$(date +%Y%m%d-%H%M%S)" 2>/dev/null \
            && log "конфиги/ключи сохранены в $BAK_ROOT (удалите сами)" \
            || rm -rf /etc/smart-dpi-vpn/awg
    fi
    systemctl daemon-reload
    log "удалено. zapret2 продолжает работать как раньше."
}

# ------------------------------------------------------------ stop/start
do_stop() {
    require_root
    systemctl stop vpn-smart.timer amneziawg vless-client 2>/dev/null
    rm -rf /run/smart-dpi-vpn
    log "остановлено: LAN на прямом+zapret, конфиги на месте"
}
do_start() {
    require_root
    [ -f "$ENV_DST" ] || die "нет $ENV_DST — сначала install"
    systemctl start vpn-core.timer vpn-dns-proxy retry-relay retry-relay-watchdog.timer 2>/dev/null || true
    systemctl start smart-dns 2>/dev/null || true
    if [ "$(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)" = vless ]; then
        systemctl start vless-client 2>/dev/null || warn "vless-client не стартовал (нет config.json?)"
    else
        systemctl start amneziawg 2>/dev/null || warn "amneziawg не стартовал (нет awg0.conf?)"
    fi
    log "запущено"
}

# -------------------------------------------------------- status / check
do_status() {
    for u in amneziawg vless-client vpn-core.timer vpn-dns-proxy retry-relay retry-relay-watchdog.timer dnsmasq smart-dns zapret2; do
        printf "%-20s %s\n" "$u" "$(systemctl is-active $u 2>/dev/null)"
    done
    echo "транспорт: $(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)"
    if [ -f /var/lib/smart-dpi-vpn/vless/active ]; then
        echo "VLESS: $(cat /var/lib/smart-dpi-vpn/vless/active 2>/dev/null)"
    fi
}
do_check() {
    require_root
    local pass=0 fail=0
    ck() { if eval "$2" >/dev/null 2>&1; then echo -e "\e[1;32mPASS\e[0m $1"; pass=$((pass+1));
           else echo -e "\e[1;31mFAIL\e[0m $1"; fail=$((fail+1)); fi; }
    local transport
    transport=$(cat /var/lib/smart-dpi-vpn/vpn/transport 2>/dev/null || echo awg)
    ck "split.env"               '[ -r /etc/smart-dpi-vpn/split.env ]'
    ck "fwmark-правило"           'ip rule show | grep -q "fwmark 0x100"'
    ck "nft set vpn_learned_ip"   'nft list set inet awg_split vpn_learned_ip'
    ck "nft set tg_always"        'nft list set inet awg_split tg_always | grep -q 149.154'
    ck "SmartDNS active"          'systemctl is-active --quiet smart-dns'
    ck "SmartDNS отвечает"        'dig +short +time=3 @127.0.0.1 -p 5300 example.com | grep -qE "^[0-9]"'
    ck "DNS через dnsmasq (127.0.0.1)" 'dig +short +time=3 @127.0.0.1 google.com | grep -qE "^[0-9]"'
    ck "nftables enabled"         'systemctl is-enabled --quiet nftables'
    ck "zapret2 enabled"          '! systemctl list-unit-files 2>/dev/null | grep -q "^zapret2.service" || systemctl is-enabled --quiet zapret2'
    ck "timer vpn-core"           'systemctl is-active --quiet vpn-core.timer'
    ck "vpn-dns-proxy active"     'systemctl is-active --quiet vpn-dns-proxy'
    ck "retry-relay active"       'systemctl is-active --quiet retry-relay'
    ck "watchdog retry активен"   'systemctl is-active --quiet retry-relay-watchdog.timer'
    ck "nozapret endpoint"        '[ -n "$(cat /var/lib/smart-dpi-vpn/endpoint 2>/dev/null)" ] && grep -q "$(cat /var/lib/smart-dpi-vpn/endpoint 2>/dev/null)" <(nft list set inet zapret2 nozapret 2>/dev/null)'
    ck "панель закрыта с WAN"     '/usr/local/sbin/panel-guard.sh check'
    ck "host-agent active"        'systemctl is-active --quiet smart-dpi-agent'
    if [ "$transport" = vless ]; then
        ck "транспорт vless"          '[ "$(cat /var/lib/smart-dpi-vpn/vpn/transport)" = vless ]'
        ck "TUN vless0"               'ip link show vless0'
        ck "vless-client active"      'systemctl is-active --quiet vless-client'
        ck "выход через VLESS (socks)" 'curl -s -o /dev/null -m 8 --socks5-hostname 127.0.0.1:10809 https://www.google.com/generate_204'
        ck "таблица 100 -> vless0"    'ip route show table 100 | grep -q "default dev vless0"'
        ck "FORWARD LAN->vless0"      'nft list chain ip filter FORWARD 2>/dev/null | grep -q vless0 || nft list chain inet filter FORWARD 2>/dev/null | grep -q vless0'
    else
        ck "интерфейс awg0"          'ip link show awg0'
        ck "handshake <120с"          '[ $(( $(date +%s) - $(awg show awg0 latest-handshakes | awk "{print \$2}") )) -lt 120 ]'
        ck "выход через awg0"         'curl -s -o /dev/null -m 8 --interface awg0 https://www.telegram.org/'
        ck "таблица 100"              'ip route show table 100 | grep -q "default dev awg0"'
        ck "FORWARD LAN->awg0"        'nft list chain inet awg_split forward_accept | grep -q awg0'
        ck "NAT в туннель"            'nft list chain inet awg_split postrouting_masq | grep -q masquerade'
        ck "amneziawg enabled"        'systemctl is-enabled --quiet amneziawg'
        # Прямой поток = ответ Telegram на LAN-адрес (без туннеля/SNAT).
        # Туннельные сессии отвечают на 10.9.0.33, а свой curl --interface awg0
        # идёт с src=10.9.0.33 — это НЕ прямые потоки.
        ck "нет прямых потоков Telegram" '[ -z "$(conntrack -L 2>/dev/null | grep -E "src=(149\.154\.|91\.108\.)" | grep -E "dst=192\.168\.10\.")" ]'
    fi
    echo "———"
    echo "PASS=$pass FAIL=$fail"
    [ "$fail" -eq 0 ]
}

case "${1:-}" in
install)   do_install ;;
uninstall) do_uninstall "${2:-}" ;;
stop)      do_stop ;;
start)     do_start ;;
status)    do_status ;;
check)     do_check ;;
doctor)    bash "$DIR/scripts/preflight.sh" ;;
deps)      bash "$DIR/scripts/install-deps.sh" ;;
zapret2)   shift; bash "$DIR/scripts/install-zapret2.sh" "$@" ;;
amneziawg) shift; bash "$DIR/scripts/install-amneziawg.sh" "$@" ;;
vless)     shift; bash "$DIR/scripts/install-vless.sh" "$@" ;;
docker)    shift; bash "$DIR/scripts/install-docker.sh" "$@" ;;
panel)     shift; bash "$DIR/scripts/install-panel.sh" "$@" ;;
*) sed -n '2,21p' "$0"; exit 1 ;;
esac
