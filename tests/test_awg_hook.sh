#!/bin/bash
# Тест awg-hook: сброс conntrack при смене адреса туннеля ИЛИ endpoint.
# Все внешние команды (ip/conntrack/nft/iptables/logger) подменяются фейками,
# пути к split.env/awg0.conf/состоянию — через AWG_* переменные.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/files/awg-hook.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/state"

cat > "$T/env" <<'EOF'
WAN_IF=wan0
WAN_GW=192.0.2.1
LAN_NET=192.168.0.0/24
EOF

cat > "$T/conf" <<'EOF'
[Interface]
Address = 100.112.54.248/32
PrivateKey = test

[Peer]
PublicKey = test
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = 198.51.100.10:1000
EOF

cat > "$T/bin/ip" <<'FAKE'
#!/bin/bash
if [ "${1:-}" = "-4" ]; then
    echo "7: awg0    inet ${FAKE_ADDR}/32 scope global awg0"
    exit 0
fi
echo "$*" >> "${IP_LOG:?}"
exit 0
FAKE

cat > "$T/bin/conntrack" <<'FAKE'
#!/bin/bash
echo "$*" >> "${CT_LOG:?}"
exit 0
FAKE

for c in nft iptables; do
cat > "$T/bin/$c" <<'FAKE'
#!/bin/bash
exit 0
FAKE
done

cat > "$T/bin/logger" <<'FAKE'
#!/bin/bash
echo "$*" >> "${LOG_LOG:?}"
exit 0
FAKE
chmod +x "$T/bin/"*

export CT_LOG="$T/ct.log"
export LOG_LOG="$T/log.log"
export IP_LOG="$T/ip.log"
TRANSPORT="$T/transport"
echo awg > "$TRANSPORT"
run_up() { # addr
    : > "$CT_LOG"
    : > "$LOG_LOG"
    : > "$IP_LOG"
    PATH="$T/bin:$PATH" FAKE_ADDR="$1" \
    AWG_ENV_FILE="$T/env" AWG_CONF_FILE="$T/conf" AWG_STATE_DIR="$T/state" \
    AWG_TRANSPORT_FILE="$TRANSPORT" \
        bash "$S" up >/dev/null 2>&1
}
run_down() {
    : > "$LOG_LOG"
    : > "$IP_LOG"
    PATH="$T/bin:$PATH" FAKE_ADDR=100.110.223.4 \
    AWG_ENV_FILE="$T/env" AWG_CONF_FILE="$T/conf" AWG_STATE_DIR="$T/state" \
    AWG_TRANSPORT_FILE="$TRANSPORT" \
        bash "$S" down >/dev/null 2>&1
}
set_endpoint() { sed -i "s|^Endpoint = .*|Endpoint = $1|" "$T/conf"; }
ct_count() { wc -l < "$CT_LOG" | tr -d ' '; }

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

# 1. первый запуск: чистить нечего, кэши пишутся
run_up 100.112.54.248
check 0 "$(ct_count)" "первый старт: conntrack не трогаем"
check "100.112.54.248" "$(cat "$T/state/awg-address")" "кэш адреса записан"
check "198.51.100.10:1000" "$(cat "$T/state/endpoint-full")" "кэш endpoint записан"

# 2. тот же адрес и endpoint (обычный рестарт) — сессии живы
run_up 100.112.54.248
check 0 "$(ct_count)" "без изменений: conntrack не трогаем"

# 3. сменился адрес — чистим старый адрес во всех четырёх направлениях
run_up 100.110.223.4
check 4 "$(ct_count)" "смена адреса: 4 направления"
check "yes" "$(grep -q -- '--orig-dst 100.112.54.248' "$CT_LOG" && echo yes || echo no)" "  orig-dst старый"
check "yes" "$(grep -q -- '--orig-src 100.112.54.248' "$CT_LOG" && echo yes || echo no)" "  orig-src старый"
check "yes" "$(grep -q -- '--reply-dst 100.112.54.248' "$CT_LOG" && echo yes || echo no)" "  reply-dst старый"
check "yes" "$(grep -q -- '--reply-src 100.112.54.248' "$CT_LOG" && echo yes || echo no)" "  reply-src старый"

# 4. адрес тот же, но endpoint другой (ch/gl делят 100.112.54.248) — чистим
set_endpoint 203.0.113.5:2000
run_up 100.110.223.4
check 4 "$(ct_count)" "смена endpoint при том же адресе: 4 направления"
check "yes" "$(grep -q -- '--reply-dst 100.110.223.4' "$CT_LOG" && echo yes || echo no)" "  чистим текущий адрес"

# 5. endpoint не менялся — повторный старт ничего не чистит
run_up 100.110.223.4
check 0 "$(ct_count)" "endpoint тот же: conntrack не трогаем"

# 6. нет кэша адреса (первый старт после обновления) — чистить нечего
rm -f "$T/state/awg-address"
set_endpoint 203.0.113.6:3000
run_up 100.110.223.4
check 0 "$(ct_count)" "нет старого адреса: flush пропущен"

# 7. CRLF в конфиге: \r не должен попадать в endpoint-full (иначе journal
#    печатает сообщение как blob)
sed -i 's/$/\r/' "$T/conf"
run_up 100.110.223.4
check "no" "$(case "$(cat "$T/state/endpoint-full")" in *$'\r'*) echo yes;; *) echo no;; esac)" \
    "CR в Endpoint отброшен"

# 8. транспорт VLESS: поднятие awg0 не переписывает table 100 (XRAY важнее)
echo vless > "$TRANSPORT"
run_up 100.110.223.4
check "no" "$(grep -q 'table 100' "$IP_LOG" && echo yes || echo no)" \
    "VLESS: up не трогает table 100"
check "yes" "$(grep -q 'транспорт VLESS' "$LOG_LOG" && echo yes || echo no)" \
    "VLESS: предупреждение в лог"

# 9. транспорт AWG: table 100 переключается на awg0 как раньше
echo awg > "$TRANSPORT"
run_up 100.110.223.4
check "yes" "$(grep -q 'route replace default dev awg0 table 100' "$IP_LOG" && echo yes || echo no)" \
    "AWG: up ставит awg0 в table 100"

# 10. down при VLESS не флашит table 100 (там маршрут vless0)
echo vless > "$TRANSPORT"
run_down
check "no" "$(grep -q 'flush table 100' "$IP_LOG" && echo yes || echo no)" \
    "VLESS: down не флашит table 100"
check "yes" "$(grep -q 'route del default dev awg0 table 100' "$IP_LOG" && echo yes || echo no)" \
    "VLESS: down убирает только awg-маршрут"

# 11. down при AWG по-прежнему очищает table 100
echo awg > "$TRANSPORT"
run_down
check "yes" "$(grep -q 'flush table 100' "$IP_LOG" && echo yes || echo no)" \
    "AWG: down флашит table 100"

# 12. PPPoE: WAN_GW пустой, endpoint маршрутизируется через ppp0 без via
cat > "$T/env-ppp" <<'EOF'
WAN_IF=ppp0
WAN_GW=
LAN_NET=192.168.0.0/24
EOF
set_endpoint 198.51.100.10:1000
echo awg > "$TRANSPORT"
: > "$IP_LOG"
PPP_RC=0
PATH="$T/bin:$PATH" FAKE_ADDR=100.110.223.4 \
AWG_ENV_FILE="$T/env-ppp" AWG_CONF_FILE="$T/conf" AWG_STATE_DIR="$T/state" \
AWG_TRANSPORT_FILE="$TRANSPORT" \
    bash "$S" up >/dev/null 2>&1 || PPP_RC=$?
check 0 "$PPP_RC" "PPPoE: up без шлюза"
check "yes" "$(grep -q 'replace 198.51.100.10/32 dev ppp0 table 100' "$IP_LOG" && echo yes || echo no)" \
    "PPPoE: endpoint через dev ppp0"

echo "---"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
