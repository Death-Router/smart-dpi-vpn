#!/bin/sh
# zapret2-excludes: гарантировать исключения в nozapret независимо от IPSET_HOOK.
#
# В nft-бэкенде zapret2 хук не вызывается, если nfset уже существует:
# create_ipset.sh запускается с `no-update`, `nft create set` падает, и
# `nfset_restore` (а с ним и IPSET_HOOK) не выполняется. Раньше это было
# незаметно только потому, что `flush ruleset` в nftables.conf удалял сеты
# при каждой загрузке. Убрали flush — хук перестал вызываться.
#
# Поэтому исключения восстанавливаем сами: после старта zapret2 (drop-in
# ExecStartPost) и при UP туннеля (awg-hook). Список берём из самого хука,
# чтобы не дублировать настройки. Идемпотентно: nft add element с auto-merge
# не создаёт дублей.
set -u

nft list table inet zapret2 >/dev/null 2>&1 || exit 0
nft list set inet zapret2 nozapret >/dev/null 2>&1 || exit 0

# базовые исключения zapret2 (private-сети и т.п.)
LIST=$(grep -vE '^[[:space:]]*(#|$)' /opt/zapret2/ipset/zapret-ip-exclude.txt 2>/dev/null | tr '\n' ' ' || true)
# плюс динамические: endpoint туннеля и подсети Telegram — их печатает хук
if [ -x /etc/zapret2.ipset.hook ]; then
    LIST="$LIST $(/etc/zapret2.ipset.hook nozapret 2>/dev/null || true)"
fi
# fallback, если хук отсутствует или пуст
case "$LIST" in
    *149.154.160.0/20*) : ;;
    *) LIST="$LIST 91.105.192.0/23 91.108.0.0/16 95.161.64.0/20 149.154.160.0/20 185.76.151.0/24" ;;
esac

EP=$(cat /var/lib/smart-dpi-vpn/endpoint 2>/dev/null || true)
[ -n "${EP:-}" ] && LIST="$LIST $EP"

for n in $LIST; do
    nft list set inet zapret2 nozapret 2>/dev/null | grep -q -- "$n" && continue
    nft add element inet zapret2 nozapret \{ "$n" \} 2>/dev/null || true
done
exit 0
