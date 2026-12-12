#!/bin/bash
# Тест досыпки dst_vpn в vpn-smart.sh после reload nftables.
#
# reload-nftables/awg-split-reload пересоздают таблицу из шаблона: сет
# dst_vpn пуст, а state-файлы routed/<домен>.ips остаются на диске. Без
# досыпки такие домены уходят напрямую до истечения TTL.
#
# Скрипт гоняется целиком; внешние команды (nft, logger, curl, …) —
# заглушки, пути состояния перекрыты VPN_SMART_*-переменными.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/files/vpn-smart.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/nft/awg_split" "$T/state/routed"
chmod +x "$T/bin"

# ---------------- заглушки внешних команд ----------------
cat > "$T/bin/nft" <<'FAKE'
#!/bin/bash
d=${FAKE_NFT_DIR:?}
[ -d "$d" ] || exit 1
has_table() { [ -f "$d/$1.table" ]; }
cmd=${1:-}; shift || true
case "$cmd" in
  list)
    case "${1:-}" in
      table)
        # nft list table inet <table>
        has_table "$3" || { echo "nft: no table $3" >&2; exit 1; }
        echo "table $2 $3 {"
        for s in "$d/$3"/*; do
          [ -f "$s" ] || continue
          echo "	set ${s##*/} {"
          while IFS= read -r ip; do [ -n "$ip" ] && echo "		$ip"; done < "$s"
          echo "	}"
        done
        echo "}"
        ;;
      set)
        # nft list set inet <table> <set>
        has_table "$3" || exit 1
        f="$d/$3/$4"
        [ -f "$f" ] || exit 1
        echo "table $2 $3 {"
        echo "	set $4 {"
        while IFS= read -r ip; do [ -n "$ip" ] && echo "		$ip"; done < "$f"
        echo "	}"
        echo "}"
        ;;
      *) exit 1 ;;
    esac
    ;;
  get)
    # nft get element inet <table> <set> { <ip> }
    [ "${1:-}" = element ] || exit 1
    f="$d/$3/$4"
    [ -f "$f" ] || exit 1
    grep -qxF -- "$6" "$f" || exit 1
    echo "$6"
    ;;
  add|delete)
    # nft add|delete element inet <table> <set> { <ip> }
    [ "${1:-}" = element ] || exit 1
    mkdir -p "$d/$3"
    f="$d/$3/$4"
    : >> "$f"
    if [ "$cmd" = add ]; then
      grep -qxF -- "$6" "$f" || echo "$6" >> "$f"
    else
      grep -vxF -- "$6" "$f" > "$f.tmp" || true
      mv "$f.tmp" "$f"
    fi
    ;;
  flush)
    [ "${1:-}" = set ] || exit 1
    : > "$d/$3/$4"
    ;;
  *) exit 1 ;;
esac
FAKE

cat > "$T/bin/logger" <<'FAKE'
#!/bin/bash
printf '%s\n' "$*" >> "${FAKE_LOG:?}"
FAKE

# health-URL проходит только через www.telegram.org, пробы доменов — нет
cat > "$T/bin/curl" <<'FAKE'
#!/bin/bash
case "$*" in
  *www.telegram.org*) exit 0 ;;
  *) exit 1 ;;
esac
FAKE

printf '#!/bin/bash\nexit 0\n' > "$T/bin/ping"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/conntrack"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/journalctl"
printf '#!/bin/bash\nexit 0\n' > "$T/bin/systemctl"
chmod +x "$T/bin"/*

# ---------------- окружение скрипта ----------------
export FAKE_NFT_DIR="$T/nft"
export FAKE_LOG="$T/log"
: > "$FAKE_LOG"
printf 'WAN_IF=fake0\nWAN_GW=10.0.0.1\n' > "$T/split.env"
: > "$T/nft/awg_split.table"   # таблица есть
SET="$T/nft/awg_split/dst_vpn"
: > "$SET"

run() {
    PATH="$T/bin:$PATH" \
    VPN_SMART_ENV="$T/split.env" \
    VPN_SMART_STATE_DIR="$T/state" \
    VPN_SMART_HOPELESS="$T/hopeless.txt" \
    VPN_SMART_EP_CACHE="$T/endpoint" \
    bash "$S" 2>&1
}
set_items() { grep -vxF -- '' "$SET" 2>/dev/null | sort; }
count_in() { grep -cxF -- "$1" "$SET" 2>/dev/null || true; }
sum_in() { local t=0 p; for p in "$@"; do t=$((t + $(count_in "$p"))); done; echo "$t"; }
log_count() { grep -cF -- "$1" "$FAKE_LOG" 2>/dev/null || true; }

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

# 1. пустой dst_vpn + state-файл: адреса досыпаются
printf '1.1.1.1\n2.2.2.2\n\n3.3.3.3\n' > "$T/state/routed/blocked.example.ips"
run >/dev/null
check 3 "$(sum_in 1.1.1.1 2.2.2.2 3.3.3.3)" \
    "досыпка: 1.1.1.1, 2.2.2.2, 3.3.3.3 в сете"
check '1.1.1.1 2.2.2.2 3.3.3.3' "$(set_items | tr '\n' ' ' | sed 's/ $//')" \
    "досыпка: пустая строка state-файла пропущена"
check 1 "$(log_count 'dst_vpn: восстановлено 3 адресов')" "досыпка: в логе 3 адреса"

# 2. повторный прогон ничего не дублирует и молчит
run >/dev/null
check 3 "$(sum_in 1.1.1.1 2.2.2.2 3.3.3.3)" \
    "повтор: те же три адреса"
check 3 "$(set_items | wc -l | tr -d ' ')" "повтор: без дублей ($(set_items | tr '\n' ' '))"
check 1 "$(log_count 'dst_vpn: восстановлено')" "повтор: второй досыпки нет"

# 3. часть адресов уже в сете: досыпаются только недостающие
: > "$SET"
printf '2.2.2.2\n' >> "$SET"
printf '1.1.1.1\n2.2.2.2\n' > "$T/state/routed/partial.example.ips"
rm -f "$T/state/routed/blocked.example.ips"
run >/dev/null
check 2 "$(log_count 'dst_vpn: восстановлено')" \
    "частично: в логах 2 досыпки (прогон 1 — 3 адреса, прогон 3 — 1 адрес)"
check '1.1.1.1 2.2.2.2' "$(set_items | tr '\n' ' ' | sed 's/ $//')" \
    "частично: в сете оба адреса, 2.2.2.2 ровно один раз"
check 1 "$(count_in '2.2.2.2')" "частично: существующий адрес не продублирован"

# 4. нет таблицы awg_split: цикл пропущен, детектор не работает
rm -f "$T/nft/awg_split.table"
: > "$SET"
rm -f "$T/state/routed"/*.ips "$T/state/routed"/*
: > "$FAKE_LOG"
printf '4.4.4.4\n' > "$T/state/routed/notable.example.ips"
run >/dev/null
check 0 "$(count_in '4.4.4.4')" "нет таблицы: адрес не досыпан"
check 1 "$(log_count 'таблица inet awg_split недоступна')" \
    "нет таблицы: запись в лог о пропуске цикла"
check 0 "$(log_count 'dst_vpn: восстановлено')" "нет таблицы: досыпки нет"

# 5. несколько state-файлов и повторные IP в них схлопываются
: > "$T/nft/awg_split.table"
: > "$SET"
: > "$FAKE_LOG"
printf '5.5.5.5\n6.6.6.6\n' > "$T/state/routed/a.example.ips"
printf '6.6.6.6\n7.7.7.7\n' > "$T/state/routed/b.example.ips"
rm -f "$T/state/routed/notable.example.ips"
run >/dev/null
check '5.5.5.5 6.6.6.6 7.7.7.7' "$(set_items | tr '\n' ' ' | sed 's/ $//')" \
    "два файла: объединение без дублей"
check 1 "$(count_in '6.6.6.6')" "два файла: повторный IP один раз"
check 1 "$(log_count 'dst_vpn: восстановлено 3 адресов')" \
    "два файла: в логе 3 новых адреса"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
