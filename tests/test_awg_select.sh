#!/bin/bash
# Тест логики awg-select: выбор живого сервера с памятью о недоступных.
# Не требует systemd/root: пути подменяются через AWG_SRV/AWG_STATE,
# переключение отключено AWG_DRY=1.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/files/awg-select.sh"
T=$(mktemp -d)
mkdir -p "$T/servers" "$T/state"
for c in ee gl md xx; do
    printf '[Peer]\nEndpoint = 203.0.113.1:1000\n' > "$T/servers/$c.conf"
done
mkdir -p "$T/disabled"
export AWG_SRV="$T/servers" AWG_STATE="$T/state" AWG_DIS="$T/disabled" AWG_DRY=1

pick() { bash "$S" next | sed 's/ (dry)//'; }
set_active() { echo "$1" > "$T/state/active_server"; }

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok+1))
    else echo "FAIL $3: ожидали '$1', получили '$2'"; fail=$((fail+1)); fi
}

# порядок по алфавиту: ee, gl, md, xx — активен gl
set_active gl
check "md" "$(pick)" "next: все живы → следующий (md)"

bash "$S" fail md >/dev/null; bash "$S" fail md >/dev/null
check "xx" "$(pick)" "next: md плохой (2 падения) → xx"

bash "$S" fail xx >/dev/null; bash "$S" fail xx >/dev/null
check "ee" "$(pick)" "next: md/xx плохие → ee по кругу"

bash "$S" fail ee >/dev/null; bash "$S" fail ee >/dev/null
out=$(pick)
case "$out" in
    ee|md|xx) echo "PASS next: все плохие → взят самый давний ($out)"; ok=$((ok+1)) ;;
    *) echo "FAIL next: все плохие → '$out'"; fail=$((fail+1)) ;;
esac

bash "$S" ok md >/dev/null
check "md" "$(pick)" "ok снимает метку плохого"

bash "$S" fail md >/dev/null
check "yes" "$([ -f "$T/state/fail-md" ] && echo yes || echo no)" "fail ставит метку"

# --- отключённые ---
set_active gl
bash "$S" disable md >/dev/null
check "no" "$([ -f "$T/servers/md.conf" ] && echo yes || echo no)" "disable убирает из пула"
check "yes" "$([ -f "$T/disabled/md.conf" ] && echo yes || echo no)" "disable кладёт в disabled"
check "md" "$(bash "$S" disabled | awk 'NR==2{print $1}')" "disabled показывает сервер"

if bash "$S" disable gl >/dev/null 2>&1; then
    echo "FAIL disable активного: должен отказать"; fail=$((fail+1))
else
    echo "PASS disable активного запрещён"; ok=$((ok+1))
fi

bash "$S" enable md >/dev/null
check "yes" "$([ -f "$T/servers/md.conf" ] && echo yes || echo no)" "enable возвращает в пул"

# --- качество (ночные замеры) ---
mkdir -p "$T/state/metrics"
cat > "$T/state/metrics/ee" <<EOF
checked_at=$(date +%s)
alive=1
ping_ms=23.4
jitter_ms=1.2
loss_pct=0
down_mbps=87.5
up_mbps=12.5
method=tcp
endpoint=203.0.113.1:1000
EOF
out=$(bash "$S" quality)
case "$out" in
    *ee*23.4*87.5*12.5*) echo "PASS quality: ping/скорость из metrics"; ok=$((ok+1)) ;;
    *) echo "FAIL quality: '$out'"; fail=$((fail+1)) ;;
esac

echo "———"
echo "PASS=$ok FAIL=$fail"
rm -rf "$T"
[ "$fail" -eq 0 ]
