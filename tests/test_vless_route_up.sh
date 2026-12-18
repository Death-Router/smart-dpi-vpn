#!/bin/bash
# Тест vless-route-up.sh: маршрут table 100 после старта sing-box.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/files/vless-route-up.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
export IP_LOG="$T/ip.log" LOG_LOG="$T/log.log" CNT="$T/cnt"
TRANSPORT="$T/transport"

cat > "$T/bin/ip" <<'FAKE'
#!/bin/bash
if [ "${1:-}" = "link" ] && [ "${2:-}" = "show" ] && [ "${3:-}" = "vless0" ]; then
    n=$(cat "$CNT" 2>/dev/null || echo 0)
    n=$((n + 1))
    echo "$n" > "$CNT"
    if [ "$n" -gt "${FAKE_IFACE_AFTER:-0}" ]; then exit 0; fi
    exit 1
fi
echo "$*" >> "$IP_LOG"
if [ "${1:-}" = "rule" ] && [ "${2:-}" = "show" ]; then
    [ "${FAKE_RULE_EXISTS:-0}" = "1" ] && echo "100: from all fwmark 0x100/0x100 lookup 100"
    exit 0
fi
exit 0
FAKE
cat > "$T/bin/sleep" <<'FAKE'
#!/bin/bash
echo "sleep $*" >> "$IP_LOG"
exit 0
FAKE
cat > "$T/bin/logger" <<'FAKE'
#!/bin/bash
echo "$*" >> "$LOG_LOG"
exit 0
FAKE
chmod +x "$T/bin/"*

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

run() { # iface_after rule_exists
    : > "$IP_LOG"; : > "$LOG_LOG"; : > "$CNT"
    PATH="$T/bin:$PATH" FAKE_IFACE_AFTER="$1" FAKE_RULE_EXISTS="$2" \
    VLESS_TRANSPORT_FILE="$TRANSPORT" VLESS_ENSURE_FORWARD=/nonexistent \
        bash "$S" >/dev/null 2>&1
    echo $?
}
has() { grep -qF -- "$1" "$IP_LOG" && echo yes || echo no; }

# 1. транспорт AWG — table 100 не трогаем, даже если интерфейс есть
echo awg > "$TRANSPORT"
check 0 "$(run 0 0)" "AWG: exit 0"
check no "$(has 'route replace')" "AWG: маршрут не меняется"

# 2. VLESS: vless0 появляется не сразу — ждём и только потом ставим маршрут
echo vless > "$TRANSPORT"
check 0 "$(run 2 0)" "VLESS: exit 0 после ожидания TUN"
check yes "$(has 'route replace default dev vless0 table 100')" "VLESS: маршрут в table 100"
check yes "$(has 'rule add pref 100 fwmark 0x100/0x100 lookup 100')" "VLESS: ip rule добавлен"
check 2 "$(grep -c '^sleep' "$IP_LOG")" "VLESS: 2 ожидания до появления vless0"

# 3. vless0 так и не появился — ошибка, маршрут не ставим
check 1 "$(run 999 0)" "VLESS: exit 1 без TUN"
check no "$(has 'route replace')" "VLESS: без TUN маршрут не ставится"
check yes "$(grep -q 'не появился' "$LOG_LOG" && echo yes || echo no)" "VLESS: предупреждение в лог"

# 4. правило уже есть — не дублируем
check 0 "$(run 0 1)" "VLESS (rule есть): exit 0"
check yes "$(has 'route replace default dev vless0 table 100')" "VLESS (rule есть): маршрут"
check no "$(has 'rule add')" "VLESS (rule есть): ip rule не дублируется"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
