#!/bin/bash
# Тест patch-awg-quick.sh: замена пути конфига, идемпотентность, коды ошибок.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PATCH="$ROOT/packaging/scripts/patch-awg-quick.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

cat > "$T/awg-quick" <<'EOF'
[[ $CONFIG_FILE =~ ^[a-zA-Z0-9_=+.-]{1,15}$ ]] && CONFIG_FILE="/etc/amnezia/amneziawg/$CONFIG_FILE.conf"
Configuration found at /etc/amnezia/INTERFACE.conf
EOF
chmod 0755 "$T/awg-quick"
bash "$PATCH" "$T/awg-quick"
grep -qF '/etc/smart-dpi-vpn/awg/$CONFIG_FILE.conf' "$T/awg-quick"
! grep -qF '/etc/amnezia/amneziawg/' "$T/awg-quick"
[ "$(stat -c %a "$T/awg-quick")" = 755 ]
before=$(sha256sum "$T/awg-quick")
bash "$PATCH" "$T/awg-quick"
[ "$(sha256sum "$T/awg-quick")" = "$before" ]

printf '#!/bin/bash\necho other\n' > "$T/other"
chmod 0755 "$T/other"
before=$(sha256sum "$T/other")
rc=0
bash "$PATCH" "$T/other" 2>/dev/null || rc=$?
[ "$rc" = 2 ]
[ "$(sha256sum "$T/other")" = "$before" ]

rc=0
bash "$PATCH" "$T/missing" 2>/dev/null || rc=$?
[ "$rc" = 1 ]

# В репозитории бандл уже переведён на новый путь.
! grep -qF '/etc/amnezia/amneziawg/' "$ROOT/packaging/bin/awg-quick"
grep -qF '/etc/smart-dpi-vpn/awg/' "$ROOT/packaging/bin/awg-quick"

# Вызывающие установка/обновление считают rc=2 фатальной ошибкой (не warning).
for s in packaging/scripts/awg-update.sh packaging/scripts/install-amneziawg.sh; do
    body=$(sed -n '/patch_quick()\|patch_awg_quick()/,/^}/p' "$ROOT/$s")
    printf '%s\n' "$body" | grep -q 'return 1'
    ! printf '%s\n' "$body" | grep -q 'ВНИМАНИЕ'
done

echo OK
