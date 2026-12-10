#!/bin/sh
# Идемпотентная перезагрузка table inet awg_split
# (nft -f дописывает правила — сначала удаляем таблицу).
nft delete table inet awg_split 2>/dev/null
nft -f /etc/nftables.d/30-awg-split.nft
