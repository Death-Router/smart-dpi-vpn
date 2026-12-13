# premium-fetch — Amnezia Premium без приложения

Утилиты для работы с подпиской Amnezia Premium напрямую через gateway:
получение конфигов, переключение стран и failover — без телефона и экспорта
backup.

## Состав

| Файл | Назначение |
|---|---|
| `premium_fetch.py` | `account` (слоты/страны), `fetch <cc> --slot <uuid> [--proto awg\|vless]`, `revoke` |
| `premium-switch.sh` | переключение страны: запасной слот → проверка на `awgtest` → `awg0.conf` → рестарт |
| `premium-failover.sh` | лестница восстановления: рестарт → перевыпуск → избранные → история → last-good |

`premium-switch.sh` и `premium-failover.sh` лежат в `packaging/scripts/` и
ставятся в `/usr/local/sbin/` установщиком.

## Как работает переключение

1. В панели (Smart VPN → Серверы) выбирается страна.
2. `premium-switch.sh` берёт **запасной** `installation_uuid` и запрашивает
   конфиг через `v1/config`.
3. Конфиг поднимается на временном `awgtest`; если handshake/выход есть —
   ставится в `awg0.conf` и `amneziawg` перезапускается.
4. При неудаче текущий туннель не трогается, страна помечается `fail`
   (в UI красная).

Два слота (`SLOT_A`/`SLOT_B`, файл `/var/lib/amnezia/premium/router-slots`)
позволяют проверять новый конфиг, не убивая активный peer.

## Состояние

```
/var/lib/amnezia/premium/router-slots     # SLOT_A, SLOT_B, ACTIVE
/var/lib/amnezia/premium/active_country
/var/lib/amnezia/premium/favorites        # по строке, порядок failover
/var/lib/amnezia/premium/history          # "timestamp cc"
/var/lib/amnezia/premium/status-<cc>      # "ok|fail <timestamp>"
/var/lib/amnezia/premium/last-good.conf
/etc/amnezia/premium/activation.key       # ключ vpn://, 600
```

Ключ вводится в панели (Smart VPN → Amnezia Premium) и проверяется через
`premium_fetch.py account --json`.

## Команды

```bash
premium_fetch.py account                 # слоты, лимит, страны
premium_fetch.py account --json
premium_fetch.py fetch ch --slot UUID --out /tmp/ch.conf
premium_fetch.py fetch kz --proto vless --slot UUID --out /tmp/kz.json
premium_fetch.py revoke --uuid UUID --country ch --yes

/usr/local/sbin/premium-switch.sh ch     # переключить активный сервер
/usr/local/sbin/premium-failover.sh      # восстановить туннель
/usr/local/sbin/vless-switch.sh premium kz   # VLESS-транспорт по стране
/usr/local/sbin/vless-switch.sh link 'vless://…'  # VLESS по ссылке
/usr/local/sbin/vless-off.sh             # вернуться на AmneziaWG
```

### VLESS

Для VLESS gateway ждёт в `public_key` **UUID клиента**, а не x25519-ключ:
сервер подставляет его в `id` vless-outbound'а (так делает клиент Amnezia).
`--proto vless` пишет готовый **sing-box outbound** (VLESS+REALITY/TLS) —
его подхватывает `vless-switch.sh` и оборачивает в конфиг с TUN `vless0`
и socks `127.0.0.1:10809`.

## Ограничения

- **Лимит устройств** (`max_device_count`, у нас 7): каждый `installation_uuid`
  — слот; под роутер заняты два, остальные — телефон/другие устройства.
- **Native-слоты** (`country_config`) нельзя переиспользовать для gateway —
  `422`; их можно только отозвать.
- **CAPTCHA**: при подозрительной активности gateway отдаёт 402; headless
  её не решает, операция просто не проходит.
- **Доступность стран**: API выдаёт конфиг, но конкретный endpoint может не
  отвечать — поэтому switch всегда проверяет handshake.
- **Секреты**: ключ и `awg0.conf` — приватные, в git не попадают.
