#!/bin/bash
# Тест ensure-main-forward.sh: правила только в runtime, legacy-строки в
# nftables.conf удаляются по точному совпадению, чужие правила с awg0 целы.
# nft подменяется фейком, /etc/nftables.conf — через AWG_NFTABLES_CONF.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/scripts/ensure-main-forward.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
export FAKE_NFT_STATE="$T/rules"
mkdir -p "$T/bin" "$T/backup"
: > "$FAKE_NFT_STATE"

cat > "$T/bin/nft" <<'FAKE'
#!/bin/bash
# Фейковый nft: одна цепочка ip filter FORWARD, состояние — файл
# "handle<TAB>правило", новые правила вставляются в начало.
st=${FAKE_NFT_STATE:?}
[ -f "$st" ] || : > "$st"
dir=${st%/*}
[ "${1:-}" = "-a" ] && shift
cmd=${1:-}; shift || true
case "$cmd" in
  list)
    [ "${1:-}" = chain ] || exit 1
    [ "${2:-} ${3:-}" = "ip filter" ] || exit 1
    [ "${4:-}" = FORWARD ] || exit 1
    echo "table ip filter {"
    echo "	chain FORWARD {"
    while IFS=$'\t' read -r h r; do
      [ -n "${h:-}" ] || continue
      echo "		$r # handle $h"
    done < "$st"
    echo "	}"
    echo "}"
    ;;
  insert)
    [ "$1" = rule ] || exit 1
    [ "$2 $3" = "ip filter" ] || exit 1
    [ "$4" = FORWARD ] || exit 1
    shift 4
    out=""
    while [ $# -gt 0 ]; do
      case "$1" in
        iifname|oifname) out+="$1 \"$2\" "; shift 2 ;;
        *) out+="$1 "; shift ;;
      esac
    done
    out=${out% }
    h=$(cat "$dir/next" 2>/dev/null || echo 10)
    echo $((h + 1)) > "$dir/next"
    { printf '%s\t%s\n' "$h" "$out"; cat "$st"; } > "$st.tmp"
    mv "$st.tmp" "$st"
    ;;
  delete)
    [ "$1" = rule ] || exit 1
    [ "$2 $3" = "ip filter" ] || exit 1
    [ "$4" = FORWARD ] || exit 1
    [ "$5" = handle ] || exit 1
    grep -v "^$6	" "$st" > "$st.tmp" || true
    mv "$st.tmp" "$st"
    ;;
  *) exit 1 ;;
esac
FAKE
chmod +x "$T/bin/nft"

CONF="$T/nftables.conf"
run() { PATH="$T/bin:$PATH" AWG_NFTABLES_CONF="$CONF" bash "$S" enp3s0 "$T/backup" "$@" 2>&1; }
count_rules() { grep -cF -- "$1" "$FAKE_NFT_STATE" 2>/dev/null || true; }
count_conf() { grep -cF -- "$1" "$CONF" 2>/dev/null || true; }
FWD='iifname "enp3s0" oifname "awg0"'
REV='iifname "awg0" oifname "enp3s0"'
FWD_LEGACY='iifname "enp3s0" oifname "awg0" counter accept'
REV_LEGACY='iifname "awg0" oifname "enp3s0" ct state established,related counter accept'
USER_NAT='ip saddr 192.168.0.0/24 oifname "awg0" counter masquerade'
USER_FWD='iifname "enp3s0" oifname "awg0" meta mark 0x100 counter accept'

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

mkconf() {
cat > "$CONF" <<EOF
#!/usr/sbin/nft -f
# почему не flush ruleset — комментарий, не директива
table ip filter {
	chain FORWARD {
		type filter hook forward priority filter; policy drop;
		${FWD_LEGACY}
		${REV_LEGACY}
		${USER_FWD}
		iifname "enp3s0" oifname "enp2s0" counter accept
	}
}
table ip nat {
	chain POSTROUTING {
		type nat hook postrouting priority srcnet; policy accept;
		${USER_NAT}
	}
}
EOF
}

# 1. обычный запуск: правила в runtime, legacy-строки из конфига убраны,
#    чужие правила с awg0 (NAT и свой FORWARD) не тронуты
mkconf
run >/dev/null
check 1 "$(count_rules "$FWD")" "runtime: прямое правило добавлено"
check 1 "$(count_rules "$REV")" "runtime: обратное правило добавлено"
check 0 "$(count_conf "$FWD_LEGACY")" "конфиг: legacy-строка удалена"
check 0 "$(count_conf "$REV_LEGACY")" "конфиг: legacy-обратная удалена"
check 1 "$(count_conf "$USER_NAT")" "конфиг: чужой NAT с awg0 цел"
check 1 "$(count_conf "$USER_FWD")" "конфиг: чужое FORWARD-правило цело"
check 1 "$(ls "$T/backup" | wc -l)" "сделан бэкап конфига"

# 2. повторный запуск ничего не дублирует
run >/dev/null
check 1 "$(count_rules "$FWD")" "повтор: без дубля прямого"
check 1 "$(count_rules "$REV")" "повтор: без дубля обратного"

# 3. дубли в runtime схлопываются до одного экземпляра
printf '1\t%s counter accept\n2\t%s counter accept\n3\t%s counter accept\n4\t%s ct state established,related counter accept\n' \
    "$FWD" "$FWD" "$FWD" "$REV" > "$FAKE_NFT_STATE"
mkconf
run >/dev/null
check 1 "$(count_rules "$FWD")" "дубли: осталось одно прямое"
check 1 "$(count_rules "$REV")" "дубли: осталось одно обратное"

# 4. --remove: снимает только наши правила, чужие строки в конфиге целы
run --remove >/dev/null
check 0 "$(count_rules "$FWD")" "remove: прямое правило снято"
check 0 "$(count_rules "$REV")" "remove: обратное правило снято"
check 1 "$(count_conf "$USER_NAT")" "remove: чужой NAT цел"
check 1 "$(count_conf "$USER_FWD")" "remove: чужое FORWARD цело"

# 5. конфиг без chain FORWARD: не падаем
: > "$FAKE_NFT_STATE"
printf 'table ip filter {\n\tchain INPUT {\n\t\ttype filter hook input priority filter; policy accept;\n\t}\n}\n' > "$CONF"
run >/dev/null
check 0 "$?" "без chain FORWARD: rc=0"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
