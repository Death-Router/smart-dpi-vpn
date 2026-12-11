#!/bin/bash
# Тест pool-import: чужие конфиги без PostUp получают хуки, свои — не дублируют.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
S="$ROOT/packaging/scripts/pool-import.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/src/servers" "$T/dest"

# pool-import требует root; подменяем только проверку id -u
cat > "$T/bin/id" <<'FAKE'
#!/bin/sh
if [ "${1:-}" = "-u" ]; then echo 0; exit 0; fi
exec /usr/bin/id "$@"
FAKE
chmod +x "$T/bin/id"

cat > "$T/src/servers/no-hooks.conf" <<'EOF'
[Interface]
Address = 100.64.0.2/32
PrivateKey = test

[Peer]
PublicKey = test
AllowedIPs = 0.0.0.0/0
Endpoint = 198.51.100.1:5000
EOF

cat > "$T/src/servers/with-hooks.conf" <<'EOF'
[Interface]
Table = off
PostUp = /usr/local/sbin/awg-hook.sh up
PostDown = /usr/local/sbin/awg-hook.sh down
Address = 100.64.0.3/32
PrivateKey = test

[Peer]
PublicKey = test
AllowedIPs = 0.0.0.0/0
Endpoint = 198.51.100.2:5000
EOF

tar -czf "$T/pool.tgz" -C "$T/src" .

out=$(PATH="$T/bin:$PATH" bash "$S" "$T/pool.tgz" --dest "$T/dest" --force 2>&1)
rc=$?
[ "$rc" = 0 ] || echo "$out" >&2

ok=0; fail=0
check() {
    if [ "$1" = "$2" ]; then echo "PASS $3"; ok=$((ok + 1))
    else echo "FAIL $3: ждали '$1', получили '$2'"; fail=$((fail + 1)); fi
}

check 0 "$rc" "импорт завершился успешно"
check 1 "$(grep -c '^PostUp' "$T/dest/servers/no-hooks.conf" 2>/dev/null || true)" "хуки добавлены в чужой конфиг"
check 1 "$(grep -c '^PostUp' "$T/dest/servers/with-hooks.conf" 2>/dev/null || true)" "хуки не задублированы"
check 1 "$(grep -c '^PostDown' "$T/dest/servers/no-hooks.conf" 2>/dev/null || true)" "PostDown добавлен"

echo "———"
echo "PASS=$ok FAIL=$fail"
[ "$fail" -eq 0 ]

