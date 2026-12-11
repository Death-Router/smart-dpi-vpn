# premium-fetch — конфиги Amnezia Premium без приложения

Утилита заменяет ручной цикл «подключиться к стране в приложении → экспортировать
backup → вытащить конфиг». Она ходит в Amnezia Gateway (`v1/config`) тем же
протоколом, что и официальный клиент, и получает готовый AWG-конфиг для нужной
страны.

## Зачем

В экспортированном `.backup` лежит `last_config` **последнего** подключения к
стране, а не свежий профиль. Поэтому страны, к которым давно не подключались,
оказываются с отозванными peer'ами: UDP уходит, сервер молчит. Утилита
перевыпускает peer через API — и делает это без телефона и без экспорта.

## Как это работает

1. Ключ активации (`vpn://…` из любого backup) даёт `api_config` и `auth_data`.
2. Из публичных S3-зеркал берётся зашифрованный список gateway-прокси; ключ
   выводится как `SHA-512(PEM публичного ключа AGW)`. Прямой
   `http://gw.amnezia.org:80/` из РФ обычно не отвечает, прокси — работают.
3. Запрос шифруется: AES-256-CBC для payload + RSA PKCS#1 v1.5 для ключа,
   ответ приходит сырым AES-CBC и расшифровывается тем же ключом.
4. Из ответа достаётся `containers[0].awg.last_config.config`, подставляется
   локальный приватный ключ вместо `$WIREGUARD_CLIENT_PRIVATE_KEY`, добавляются
   `Table = off`, `MTU`, `PostUp/PostDown` — получается обычный конфиг пула.

## Установка на роутер

Нужны `python3`, `requests`, `cryptography` (на эталоне уже есть).

```bash
install -m 755 premium_fetch.py  /usr/local/sbin/premium_fetch.py
install -m 755 premium-refresh.sh /usr/local/sbin/premium-refresh.sh
install -d -m 700 /etc/amnezia/premium
install -m 600 activation.key /etc/amnezia/premium/activation.key
install -m 600 slots          /etc/amnezia/premium/slots
install -m 644 systemd/premium-refresh.service systemd/premium-refresh.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now premium-refresh.timer
```

`activation.key` — содержимое `api_config.vpn_key` из любого `.backup`
(одна строка `vpn://…`). `slots` — по строке на страну:

```
# страна  installation_uuid
ch 7b0fd085-3d24-4b64-a1eb-769b51414630
```

## Команды

```bash
premium_fetch.py account                 # лимит устройств и выданные конфиги
premium_fetch.py fetch ch --slot UUID --out ch.conf
premium_fetch.py fetch de --out de.conf  # новый слот (если есть свободный)
premium_fetch.py revoke --uuid UUID --country de --yes
```

`premium-refresh.sh` читает `slots`, для каждой страны получает конфиг,
проверяет handshake и выход на временном `awgtest` и только потом ставит его в
`servers/<cc>.conf`. Мёртвый конфиг не заменяет рабочий. Активный сервер
пропускается: перевыпуск peer'а на ходу порвёт туннель (обновить его можно,
переключившись на другого и запустив refresh вручную).

## Ограничения

- **Лимит устройств.** У Amnezia Premium `max_device_count` (на эталоне 7).
  Каждый `installation_uuid` — отдельный слот; лишние страны требуют отзыва
  старых конфигов (`revoke`) или переиспользования существующего слота
  (`fetch --slot`), который при этом меняет страну.
- **Native-слоты.** Конфиги, выданные как `country_config`, нельзя
  переиспользовать для gateway-запросов — сервер отвечает 422.
- **CAPTCHA.** При подозрительной активности gateway отдаёт 402 с картинкой;
  headless-клиент её не решает. Скрипт пишет ошибку в журнал и не трогает пул.
- **Доступность стран.** API выдаёт конфиг, но конкретный endpoint может не
  отвечать (TSPU/инфраструктура). Поэтому refresh всегда тестирует handshake.
- **Секреты.** `activation.key` и полученные `.conf` — приватные ключи; в git
  не попадают, права 600.

## Проверено на эталоне

- `account`: 7/7 слотов, подписка до 2027-05-26.
- `fetch gl --slot …` → `91.185.83.10:8823`, handshake и выход `loc=NL`.
- `fetch ch --slot …` → `201.8.67.200:5375`, выход `31.7.56.98 loc=CH`.
- `premium-refresh.sh` обновил `ch`/`at`/`ee`, у всех трёх handshake есть;
  `at` до этого считался мёртвым.
