#!/bin/bash
# Тест retry-relay-watchdog: fail-open при падении relay, возврат после 2 проверок,
# применение при загрузке / пропаже таблицы, инертность без желаемого состояния.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/scripts/retry-relay-watchdog.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/state"
export FAKE_DIR="$T/fake" NFT_LOG="$T/nft.log" LOG_LOG="$T/log.log"
mkdir -p "$FAKE_DIR"; : > "$T/nft.log"; : > "$T/log.log"

cat > "$T/bin/systemctl" <<'FAKE'
#!/bin/bash
if [ "${1:-}" = "is-active" ] && [ -f "$FAKE_DIR/relay" ]; then exit 0; fi
exit 3
FAKE
cat > "$T/bin/ss" <<'FAKE'
#!/bin/bash
[ -f "$FAKE_DIR/port" ] && echo "LISTEN 0 100 0.0.0.0:11080 0.0.0.0:*"
exit 0
FAKE
cat > "$T/bin/nft" <<'FAKE'
#!/bin/bash
if [ "${1:-}" = "list" ] && [ "${2:-}" = "table" ]; then
    [ -f "$FAKE_DIR/table" ] && echo "table inet retry_relay { }"
    exit 0
fi
if [ "${1:-}" = "-a" ] && [ "${2:-}" = "list" ]; then
    [ -f "$FAKE_DIR/input" ] && echo 'iifname "enp3s0" tcp dport 11080 accept comment "retry-relay" # handle 1'
    exit 0
fi
exit 0
FAKE
cat > "$T/bin/logger" <<'FAKE'
#!/bin/bash
echo "$*" >> "$LOG_LOG"
FAKE
cat > "$T/nft-ctl" <<'FAKE'
#!/bin/bash
echo "$*" >> "$NFT_LOG"
case "${1:-}" in
    apply) touch "$FAKE_DIR/table" "$FAKE_DIR/input" ;;
    remove) rm -f "$FAKE_DIR/table" "$FAKE_DIR/input" ;;
esac
exit 0
FAKE
chmod +x "$T/bin/"* "$T/nft-ctl"
export PATH="$T/bin:$PATH"
DESIRED="$T/desired"

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}
run() {
    WATCHDOG_STATE_DIR="$T/state" RETRY_DESIRED_FILE="$DESIRED" \
    RETRY_NFT_BIN="$T/nft-ctl" WATCHDOG_RELAY_UNIT=retry-relay RETRY_RELAY_PORT=11080 \
        bash "$S" >/dev/null 2>&1
}
action() { sed -n 's/.*"action": "\([^"]*\)".*/\1/p' "$T/state/state.json" 2>/dev/null; }
reset() {
    rm -rf "$FAKE_DIR"/* "$T/state"/* "$T/nft.log" "$T/log.log" "$DESIRED"
    mkdir -p "$FAKE_DIR"
}
healthy() { touch "$FAKE_DIR/relay" "$FAKE_DIR/port"; }
intercept_on() { touch "$FAKE_DIR/table" "$FAKE_DIR/input"; }

# 1. желаемого состояния нет (ручное отключение) — ничего не делаем
reset; healthy; intercept_on
run
check "none" "$(action)" "desired=0: ничего не делаем"
check "" "$(cat "$NFT_LOG")" "desired=0: nft-ctl не вызывался"

# 2. загрузка: desired=1, relay здоров, таблицы нет — применяем сразу
reset; echo enabled > "$DESIRED"; healthy
run
check "applied" "$(action)" "загрузка: перехват применён"
check "apply" "$(cat "$NFT_LOG")" "загрузка: nft-ctl apply"
check 1 "$(grep -c 'перехват включён/восстановлен' "$LOG_LOG")" "загрузка: запись в лог"

# 3. relay упал (порт не слушается) — снимаем перехват (fail-open)
reset; echo enabled > "$DESIRED"; touch "$FAKE_DIR/relay"; intercept_on
run
check "removed_fail_open" "$(action)" "relay без порта: fail-open"
check 1 "$(grep -c 'fail-open' "$LOG_LOG")" "relay без порта: запись в лог"
[ -f "$FAKE_DIR/table" ] && check "no" "yes" "relay без порта: таблица снята" || check "no" "no" "relay без порта: таблица снята"
check 1 "$(cat "$T/state/auto_off")" "relay без порта: auto_off=1"

# 4. relay вернулся: сначала ждём 2 здоровых проверки, затем apply
touch "$FAKE_DIR/relay" "$FAKE_DIR/port"; : > "$NFT_LOG"
run
check "waiting_healthy" "$(action)" "возврат: 1-я проверка — ждём"
check "" "$(cat "$NFT_LOG")" "возврат: на 1-й проверке не применяем"
run
check "reapplied" "$(action)" "возврат: 2-я проверка — применили"
check "apply" "$(cat "$NFT_LOG")" "возврат: nft-ctl apply"
check 0 "$(cat "$T/state/auto_off")" "возврат: auto_off сброшен"

# 5. таблица есть, а правила INPUT нет (частичный сбой) — пересоздаём
reset; echo enabled > "$DESIRED"; healthy; touch "$FAKE_DIR/table"
run
check "applied" "$(action)" "нет INPUT-правила: пересоздаём"
check 1 "$(grep -c '^apply$' "$NFT_LOG")" "нет INPUT-правила: apply"

# 6. relay healthy, desired=1, всё на месте — ничего не трогаем
reset; echo enabled > "$DESIRED"; healthy; intercept_on
run
check "ok" "$(action)" "всё на месте: ok"
check "" "$(cat "$NFT_LOG")" "всё на месте: nft-ctl не вызывался"

# 7. relay упал, но перехват уже снят — ждём, не дёргаем nft
reset; echo enabled > "$DESIRED"; touch "$FAKE_DIR/relay"   # порт не слушается, таблицы нет
run
check "wait_relay" "$(action)" "relay лежит, перехвата нет: ждём"
check "" "$(cat "$NFT_LOG")" "relay лежит, перехвата нет: nft-ctl не вызывался"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
