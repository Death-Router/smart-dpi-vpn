#!/bin/bash
# Тест кросс-транспортного fallback в vpn-smart.sh:
#   - Amnezia не поднимается → переключение на VLESS по сохранённой подписке;
#   - VLESS не поднимается → возврат на AWG, если awg-probe показал handshake;
#   - пока активен VLESS, раз в AWG_RETURN_INTERVAL возврат на AWG, когда оживёт;
#   - повторные попытки VLESS не чаще FALLBACK_COOLDOWN.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/files/vpn-smart.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/state/routed" "$T/state/cand" "$T/state/hopeless"
export FAKE_LOG="$T/log"; : > "$FAKE_LOG"

cat > "$T/bin/nft" <<'FAKE'
#!/bin/bash
echo "nft $*" >> "$FAKE_LOG"
exit 0
FAKE
cat > "$T/bin/logger" <<'FAKE'
#!/bin/bash
echo "LOG $*" >> "$FAKE_LOG"
FAKE
cat > "$T/bin/systemctl" <<'FAKE'
#!/bin/bash
echo "systemctl $*" >> "$FAKE_LOG"
exit 0
FAKE
cat > "$T/bin/curl" <<'FAKE'
#!/bin/bash
echo "curl $*" >> "$FAKE_LOG"
[ -n "${FAKE_HEALTH_FAIL:-}" ] && exit 7
case "$*" in
  *www.telegram.org*) exit 0 ;;
  *) exit 1 ;;
esac
FAKE
printf '#!/bin/bash\nexit 0\n' > "$T/bin/ping"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/conntrack"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/journalctl"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/sleep"
cat > "$T/bin/awg-probe" <<'FAKE'
#!/bin/bash
echo "awg-probe $*" >> "$FAKE_LOG"
exit "${FAKE_PROBE_RC:-1}"
FAKE
cat > "$T/bin/vless-switch" <<'FAKE'
#!/bin/bash
echo "vless-switch $*" >> "$FAKE_LOG"
exit "${FAKE_VLESS_RC:-0}"
FAKE
cat > "$T/bin/vless-off" <<'FAKE'
#!/bin/bash
echo "vless-off $*" >> "$FAKE_LOG"
exit 0
FAKE
chmod +x "$T/bin"/*

printf 'WAN_IF=fake0\nWAN_GW=10.0.0.1\n' > "$T/split.env"
printf 'https://example.com/list.json\n' > "$T/vless.url"
: > "$T/transport"

run() {
    PATH="$T/bin:$PATH" \
    VPN_SMART_ENV="$T/split.env" \
    VPN_SMART_STATE_DIR="$T/state" \
    VPN_SMART_HOPELESS="$T/hopeless.txt" \
    VPN_SMART_EP_CACHE="$T/endpoint" \
    VPN_SMART_TRANSPORT="$T/transport" \
    VPN_SMART_VLESS_URL_FILE="$T/vless.url" \
    VPN_SMART_VLESS_SWITCH="$T/bin/vless-switch" \
    VPN_SMART_VLESS_OFF="$T/bin/vless-off" \
    VPN_SMART_AWG_PROBE="$T/bin/awg-probe" \
    VPN_SMART_AWG_RETURN_INTERVAL="${FAKE_RETURN_INTERVAL:-0}" \
    VPN_SMART_FALLBACK_COOLDOWN="${FAKE_COOLDOWN:-0}" \
    VPN_SMART_FALLBACK="${FAKE_FALLBACK:-1}" \
    bash "$S" >/dev/null 2>&1
}
reset_state() {
    : > "$FAKE_LOG"
    rm -f "$T/state"/health_fails "$T/state"/rot_fails \
          "$T/state"/vless_fallback_at "$T/state"/awg_probe_at \
          "$T/state"/cooldown_until
    rm -rf "$T/state/routed" "$T/state/cand" "$T/state/hopeless"
    mkdir -p "$T/state/routed" "$T/state/cand" "$T/state/hopeless"
}
log_count() { grep -cF -- "$1" "$FAKE_LOG" 2>/dev/null || true; }

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

# 1. Amnezia не поднимается (2 цикла) → fallback на VLESS
reset_state
echo awg > "$T/transport"
FAKE_HEALTH_FAIL=1 run
FAKE_HEALTH_FAIL=1 run
check 1 "$(log_count 'Amnezia не поднимается — переключаюсь на VLESS')" \
    "awg down → попытка VLESS"
check 1 "$(log_count 'vless-switch sub')" "vless-switch получил sub и файл подписки"
check 1 "$(log_count 'fallback: транспорт переключён на VLESS')" "успешный fallback в логе"

# 2. Повторная попытка VLESS не раньше FALLBACK_COOLDOWN
reset_state
echo awg > "$T/transport"
FAKE_COOLDOWN=120 FAKE_HEALTH_FAIL=1 run
FAKE_COOLDOWN=120 FAKE_HEALTH_FAIL=1 run
FAKE_COOLDOWN=120 FAKE_HEALTH_FAIL=1 run
FAKE_COOLDOWN=120 FAKE_HEALTH_FAIL=1 run
check 1 "$(log_count 'vless-switch sub')" "повторный fallback заторможен cooldown"

# 3. VLESS не поднимается → awg-probe ok → возврат на AWG
reset_state
echo vless > "$T/transport"
# периодическая проба (2в) выключена: проверяем именно fallback при падении VLESS
date +%s > "$T/state/awg_probe_at"
FAKE_RETURN_INTERVAL=1000000 FAKE_HEALTH_FAIL=1 FAKE_PROBE_RC=0 run
date +%s > "$T/state/awg_probe_at"
FAKE_RETURN_INTERVAL=1000000 FAKE_HEALTH_FAIL=1 FAKE_PROBE_RC=0 run
check 1 "$(log_count 'VLESS не поднимается, Amnezia доступна — возвращаю AWG')" \
    "vless down + probe ok → возврат на AWG"
check 1 "$(log_count 'vless-off')" "vless-off вызван"

# 4. VLESS не поднимается, Amnezia тоже недоступна → vless-off не вызывается
reset_state
echo vless > "$T/transport"
date +%s > "$T/state/awg_probe_at"
FAKE_RETURN_INTERVAL=1000000 FAKE_HEALTH_FAIL=1 FAKE_PROBE_RC=1 run
date +%s > "$T/state/awg_probe_at"
FAKE_RETURN_INTERVAL=1000000 FAKE_HEALTH_FAIL=1 FAKE_PROBE_RC=1 run
check 0 "$(log_count 'vless-off')" "probe fail → без переключения"
check 0 "$(log_count 'возвращаю AWG')" "probe fail → нет ложного возврата"

# 5. Пока работает VLESS — периодическая проба AWG и возврат, когда оживёт
reset_state
echo vless > "$T/transport"
FAKE_PROBE_RC=0 run
check 1 "$(log_count 'Amnezia снова доступна — возврат на AWG')" \
    "периодическая проба: возврат на AWG"
check 1 "$(log_count 'vless-off')" "периодическая проба: vless-off вызван"

# 6. Пока AWG недоступна — периодическая проба не переключает
reset_state
echo vless > "$T/transport"
FAKE_PROBE_RC=1 run
check 1 "$(log_count 'awg-probe')" "периодическая проба: awg-probe вызван"
check 0 "$(log_count 'vless-off')" "периодическая проба: без переключения"

# 7. Выключатель fallback
reset_state
echo awg > "$T/transport"
FAKE_FALLBACK=0 FAKE_HEALTH_FAIL=1 run
FAKE_FALLBACK=0 FAKE_HEALTH_FAIL=1 run
check 0 "$(log_count 'vless-switch sub')" "FALLBACK=0 → VLESS не трогаем"
check 0 "$(log_count 'awg-probe')" "FALLBACK=0 → awg-probe не вызывается"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ] || { echo '--- LOG ---'; cat "$FAKE_LOG"; }
