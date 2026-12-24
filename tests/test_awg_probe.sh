#!/bin/bash
# Тест awg-probe.sh: проверка awg0.conf на временном интерфейсе без
# переключения транспорта (Table=off, без хуков/DNS/маршрутов).
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/scripts/awg-probe.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/conf"
export FAKE_LOG="$T/log"; : > "$FAKE_LOG"
export FAKE_DIR="$T/conf"
export FAKE_SNAP="$T/snapshot.conf"

cat > "$T/bin/awg-quick" <<'FAKE'
#!/bin/bash
echo "awg-quick $*" >> "$FAKE_LOG"
if [ "${1:-}" = up ]; then
    [ -n "${FAKE_UP_FAIL:-}" ] && exit 1
    cp "$FAKE_DIR/awgprobe.conf" "$FAKE_SNAP" 2>/dev/null
    exit 0
fi
exit 0
FAKE
cat > "$T/bin/awg" <<'FAKE'
#!/bin/bash
echo "awg $*" >> "$FAKE_LOG"
echo "peer ${FAKE_HS:-0}"
FAKE
cat > "$T/bin/ip" <<'FAKE'
#!/bin/bash
echo "ip $*" >> "$FAKE_LOG"
exit 0
FAKE
cat > "$T/bin/ping" <<'FAKE'
#!/bin/bash
echo "ping $*" >> "$FAKE_LOG"
exit 0
FAKE
printf '#!/bin/bash\nexit 0\n' > "$T/bin/sleep"
chmod +x "$T/bin"/*

cat > "$T/conf/awg0.conf" <<'CONF'
[Interface]
Address = 10.0.0.2/32
PrivateKey = x
DNS = 1.1.1.1
Table = auto
PreUp = touch /tmp/preup-pwned
PostUp = /usr/local/sbin/awg-hook.sh up
PreDown = touch /tmp/predown-pwned
PostDown = /usr/local/sbin/awg-hook.sh down
postup=touch /tmp/postup2
  predown = touch /tmp/predown2

[Peer]
PublicKey = y
AllowedIPs = 0.0.0.0/0
Endpoint = 1.2.3.4:51820
CONF

run() {
    PATH="$T/bin:$PATH" \
    AWG_PROBE_CONF="${AWG_PROBE_CONF:-$T/conf/awg0.conf}" \
    AWG_PROBE_DIR="$T/conf" \
    AWG_PROBE_IF=awgprobe \
    AWG_PROBE_LOCK="$T/probe.lock" \
    bash "$S" >/dev/null 2>&1
}

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

# 1. handshake есть — успех; конфиг пробы без побочных эффектов
FAKE_HS=123 run; check 0 "$?" "handshake есть → exit 0"
check 1 "$(grep -c 'Table = off' "$FAKE_SNAP")" "в пробном конфиге Table = off"
check 0 "$(grep -Ei '^[[:space:]]*(pre|post)?(up|down|dns|saveconfig|table)[[:space:]]*=' "$FAKE_SNAP" | grep -cv '^Table = off$')" \
    "все хуки/DNS/Table вырезаны"
check 1 "$(grep -c 'AllowedIPs = 0.0.0.0/0' "$FAKE_SNAP")" "AllowedIPs сохранены"
check 1 "$(grep -c 'ip route replace 192.0.2.1/32 dev awgprobe' "$FAKE_LOG")" \
    "трафик в пробу только на 1.1.1.1/32"
check 1 "$(grep -q 'awg-quick down awgprobe' "$FAKE_LOG" && echo 1 || echo 0)" "временный интерфейс снят"
check 0 "$([ -e "$T/conf/awgprobe.conf" ] && echo 1 || echo 0)" \
    "пробный конфиг удалён"
check 0 "$(grep -c 'awg-hook' "$FAKE_LOG")" "хуки awg0 не вызывались"

# 2. handshake нет — провал
: > "$FAKE_LOG"
FAKE_HS=0 run; check 1 "$?" "нет handshake → exit 1"

# 3. нет конфига — код 2
: > "$FAKE_LOG"
AWG_PROBE_CONF="$T/nope.conf" run; check 2 "$?" "нет awg0.conf → exit 2"

# 4. интерфейс не поднялся — код 1, уборка всё равно выполнена
: > "$FAKE_LOG"
FAKE_UP_FAIL=1 FAKE_HS=1 run; check 1 "$?" "awg-quick up упал → exit 1"
check 1 "$(grep -q 'awg-quick down awgprobe' "$FAKE_LOG" && echo 1 || echo 0)" \
    "после ошибки up уборка выполнена"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
