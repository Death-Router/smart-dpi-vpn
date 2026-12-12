#!/bin/bash
# Тест бэкапа состояния Premium при `install.sh uninstall`.
#
# Раньше uninstall делал `rm -rf /etc/amnezia/premium`: ключ подписки vpn://
# терялся безвозвратно (восстановить без почты подписки нельзя). Теперь
# каталоги переносятся в $BAK_ROOT/premium.<ts>.
#
# Функция вырезается из install.sh и исполняется с перекрытыми каталогами
# (PREMIUM_ETC_DIR / PREMIUM_VAR_DIR), чтобы не трогать /etc.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
INSTALL="$ROOT/packaging/install.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

# --- синтаксис и защита от регрессии ---
if bash -n "$INSTALL" 2>"$T/syntax.err"; then echo "PASS install.sh: синтаксис"
else echo "FAIL install.sh: синтаксис: $(cat "$T/syntax.err")"; fail=$((fail + 1)); fi
uninstall=$(sed -n '/^do_uninstall() {/,/^}/p' "$INSTALL")
check 0 "$(printf '%s\n' "$uninstall" | grep -c 'rm -rf /etc/amnezia/premium')" \
    "uninstall: не удаляет /etc/amnezia/premium"
check 0 "$(printf '%s\n' "$uninstall" | grep -c 'rm -rf /var/lib/amnezia/premium')" \
    "uninstall: не удаляет /var/lib/amnezia/premium"
check 1 "$(printf '%s\n' "$uninstall" | grep -c '"\$BAK_ROOT/premium\.')" \
    "uninstall: архив premium.<ts> в \$BAK_ROOT"
check 1 "$(printf '%s\n' "$uninstall" | grep -c 'backup_premium_state "\$prem_bak"')" \
    "uninstall: вызывает backup_premium_state"

# --- вырезаем функцию и переменные каталогов из install.sh ---
vars=$(grep -E '^PREMIUM_(ETC|VAR)_DIR=' "$INSTALL")
func=$(awk '/^backup_premium_state\(\) \{/{f=1} f{print} f&&/^\}$/{exit}' "$INSTALL")
[ -n "$vars" ] && [ -n "$func" ] || { echo "FAIL не нашёл backup_premium_state в install.sh"; exit 1; }
eval "$vars"
eval "$func"

# 1. оба каталога: переносятся целиком, содержимое сохраняется
mkdir -p "$T/etc-premium/slots" "$T/var-lib-premium/last-good"
printf 'vpn://secret' > "$T/etc-premium/subscription"
printf 'slot' > "$T/etc-premium/slots/kz.conf"
printf '37.235.244.17:7995' > "$T/var-lib-premium/last-good/state"
PREMIUM_ETC_DIR="$T/etc-premium" PREMIUM_VAR_DIR="$T/var-lib-premium" \
    backup_premium_state "$T/bak/premium.1"
check 0 "$?" "оба каталога: rc=0"
check 'vpn://secret' "$(cat "$T/bak/premium.1/etc-premium/subscription" 2>/dev/null)" \
    "оба каталога: ключ подписки в архиве"
check 'slot' "$(cat "$T/bak/premium.1/etc-premium/slots/kz.conf" 2>/dev/null)" \
    "оба каталога: слоты в архиве"
check '37.235.244.17:7995' "$(cat "$T/bak/premium.1/var-lib-premium/last-good/state" 2>/dev/null)" \
    "оба каталога: last-good в архиве"
check 'no' "$([ -e "$T/etc-premium" ] && echo yes || echo no)" \
    "оба каталога: /etc/amnezia/premium перенесён, а не скопирован"
check 'no' "$([ -e "$T/var-lib-premium" ] && echo yes || echo no)" \
    "оба каталога: /var/lib/amnezia/premium перенесён"

# 2. только state-каталог: архив без пустого etc-premium
mkdir -p "$T/var2/last-good"
printf 'x' > "$T/var2/last-good/state"
PREMIUM_ETC_DIR="$T/etc-none" PREMIUM_VAR_DIR="$T/var2" \
    backup_premium_state "$T/bak/premium.2"
check 0 "$?" "только var: rc=0"
check 'no' "$([ -e "$T/bak/premium.2/etc-premium" ] && echo yes || echo no)" \
    "только var: каталог etc-premium не создан"
check 'x' "$(cat "$T/bak/premium.2/var-lib-premium/last-good/state" 2>/dev/null)" \
    "только var: состояние перенесено"

# 3. нечего сохранять: rc=1 и пустого архива нет
PREMIUM_ETC_DIR="$T/etc-none" PREMIUM_VAR_DIR="$T/var-none" \
    backup_premium_state "$T/bak/premium.3"
check 1 "$?" "пусто: rc=1"
check 'no' "$([ -e "$T/bak/premium.3" ] && echo yes || echo no)" \
    "пусто: пустой каталог архива не создан"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]
