# zapret2: отключение проверки TLS при обновлении списков (`curl -k`)

**Объект исследования:** [`bol-van/zapret2`](https://github.com/bol-van/zapret2), ветка `master`, коммит `5e35b1fde53c000284f26badcc4e862cdcfc478d` (31.12.2026).  
**Дата анализа:** 31.12.2026.  
**Тип анализа:** статический обзор исходников и shell-скриптов (без динамической проверки).  
**Класс проблемы:** нарушение целостности/доступности (integrity/availability), не RCE.

---

## 1. Суть

Все скрипты автообновления списков zapret2 скачивают данные по HTTPS, но передают `curl` флаг `-k` (`--insecure`). Он отключает одновременно:

- проверку цепочки сертификатов;
- проверку соответствия сертификата имени хоста.

TLS в этой схеме — единственный механизм аутентификации содержимого. С `-k` любой, кто может вмешаться в соединение (провайдер/DPI, прозрачный прокси, captive portal, вредоносная Wi-Fi-сеть), может подменить содержимое списков, и обновление пройдёт без каких-либо предупреждений.

Для проекта, чей заявленный противник — активный DPI/провайдер, это подрывает ключевое свойство: корректность и целостность списков, определяющих, к какому трафику применяется обход.

---

## 2. Где именно используется `-k`

| Файл | Строка | Источник |
|---|---:|---|
| `ipset/antifilter.helper` | 8 | `https://antifilter.download/list/*.lst`, `https://antifilter.network/download/ipsmart.lst` |
| `ipset/get_refilter_ipsum.sh` | 18 | `https://github.com/1andrevich/Re-filter-lists/releases/latest/download/ipsum.lst` |
| `ipset/get_refilter_domains.sh` | 18 | `https://github.com/1andrevich/Re-filter-lists/releases/latest/download/domains_all.lst` |
| `ipset/get_reestr_resolvable_domains.sh` | 21 | `https://raw.githubusercontent.com/bol-van/rulist/main/reestr_hostname_resolvable.txt` |
| `ipset/get_reestr_preresolved.sh` | 22 | `https://raw.githubusercontent.com/bol-van/rulist/main/reestr_resolved4.txt` / `reestr_resolved6.txt` |
| `ipset/get_reestr_preresolved_smart.sh` | 22 | `https://raw.githubusercontent.com/bol-van/rulist/main/reestr_smart4.txt` / `reestr_smart6.txt` |
| `ipset/get_antizapret_domains.sh` | 18 | `https://antizapret.prostovpn.org:8443/domains-export.txt` |

Через `ipset/antifilter.helper` работают все пять скриптов семейства `get_antifilter_*`:

- `get_antifilter_ip.sh`
- `get_antifilter_ipresolve.sh`
- `get_antifilter_ipsmart.sh`
- `get_antifilter_ipsum.sh`
- `get_antifilter_allyouneed.sh`

Пример (`ipset/antifilter.helper:8`):

```sh
curl --fail --max-time 150 --connect-timeout 20 --max-filesize 41943040 -k -L "$1" | cut_local >"$ZIPLISTTMP" &&
```

Пример (`ipset/get_reestr_resolvable_domains.sh:21`):

```sh
curl -H "Accept-Encoding: gzip" -k --fail --max-time 120 --connect-timeout 10 \
  --retry 4 --max-filesize $4 -o "$TMPLIST" "$1" ||
```

Дополнительно ослабляет схему:

- `-L` (следование редиректам) в `antifilter.helper` и `get_refilter_*` без `--proto '=https' --proto-redir '=https'`;
- `get_antizapret_domains.sh:18` сразу направляет поток в `gunzip -` без ограничения на распакованный объём.

---

## 3. Как обновление работает в эксплуатации

1. Установщик (`install_easy.sh`, `common/installer.sh`) настраивает периодический запуск обновления от **root**:
   - cron (`common/installer.sh:302-325`): строка вида `<minute> <hour> */2 * * /opt/zapret2/ipset/get_config.sh` — **каждые 2 часа**;
   - либо systemd-таймер `init.d/systemd/zapret2-list-update.timer` → `zapret2-list-update.service` → `ExecStart=/opt/zapret2/ipset/get_config.sh` (юнит без `User=`, т. е. запуск от root).
2. `ipset/get_config.sh` запускает выбранный в `config` скрипт `get_*.sh` (по умолчанию `get_ipban.sh`).
3. Скрипт скачивает данные и кладёт их в `ipset/`:
   - IP/CIDR-списки → `ZIPLIST` / `ZIPLIST6` → `create_ipset.sh` → наборы `zapret`/`zapret6`/`nozapret` в ipset/nftables/ipfw;
   - домены → `ZHOSTLIST` (`zapret-hosts.txt`), который демон использует как `--hostlist`.
4. Для доменных списков вызывается `hup_zapret_daemons` (`ipset/def.sh:273-282`): `killall -HUP nfqws2 dvtws2`, после чего демон перечитывает хостлисты. IP-списки применяются сразу через `create_ipset.sh`.

Таким образом, подмена списка напрямую меняет, к какому трафику применяется обход DPI и что входит в bypass-списки.

---

## 4. Модель атаки и последствия

**Кто может атаковать:** провайдер/DPI, любой узел на пути трафика, прозрачный прокси или captive portal, оператор вредоносной точки доступа. Достаточно предъявить любой сертификат (самоподписанный, на чужое имя, просроченный). Пользователь не увидит предупреждения: cron/systemd работают молча.

### 4.1. Тихая деградация обхода

Атакующий удаляет нужные домены/IP или весь список. Итог: обход «ломается» именно для тех ресурсов, которые должен обходить, и это выглядит как обычная нерабочая стратегия.

### 4.2. Навязывание обхода чужим ресурсам

Атакующий добавляет в список произвольные IP/домены или раздувает его до максимума:

- трафик к выбранным адресам начинает проходить через fake/split-стратегии — ломается связность, появляется возможность fingerprinting по характерным пакетам;
- раздутый список увеличивает потребление памяти/CPU на роутере при загрузке и перечитывании (см. раздел 6).

### 4.3. DoS демона через gzip-бомбу

При `GZIP_LISTS=1` (значение по умолчанию, `ipset/def.sh:12`) функция `zzcopy` (`ipset/def.sh:146-156`) копирует полученный gzip-файл в целевой как есть, без перепаковки. `nfqws2` читает `.gz`-хостлисты через `z_readfile()` (`nfq2/hostlist.c:69-71`, `nfq2/gzip.c`) **без ограничения на размер распакованных данных**. Достаточно отдать валидный gzip с большим коэффициентом сжатия в пределах `--max-filesize`, чтобы при следующем перечитывании списка демон исчерпал память и был убит OOM.

В `ipset/get_antizapret_domains.sh:18` аналогично: `gunzip - > "$ZDOM"` пишет в `/tmp` (tmpfs) без ограничения на распакованный объём.

### 4.4. Чего атакующий не получает

Прямого исполнения кода (RCE) нет. Содержимое списков используется как данные:

- `sed`/`awk`/`grep`, `ipset restore`, `nft -f`, `ip2net`;
- парсер хостлистов `nfqws2`;
- в `nfset_get_script_multi` (`ipset/create_ipset.sh`) есть фильтр по допустимым символам `[0-9A-Fa-f:./ ]`;
- в `ipset_restore` строки попадают в `ipset -! restore` как элементы множества.

То есть это атака на **целостность и доступность**. Однако для анти-цензурного инструмента целостность списков критична: противник может точечно отключить обход конкретных ресурсов без каких-либо видимых признаков компрометации.

---

## 5. Почему существующие защиты не спасают

- `--fail`, `--max-time`, `--connect-timeout`, `--retry`, `--max-filesize` ограничивают только сбои и размер, но не подмену содержимого.
- Проверка минимального размера смотрит на **байты скачанного файла** (для gzip — сжатого), а не на число валидных уникальных записей после фильтрации:
  - `ipset/antifilter.helper:11` — `[ $dlsize -lt 102400 ]`;
  - в `dl()` остальных скриптов — `dlsize < $3` (от 2048 до 65536 байт).
  
  Атакующий добивает файл комментариями/повторами/мусором до минимума — проверка проходит, а валидных элементов ноль.
- Нет сравнения с предыдущей версией списка (резкое падение размера или числа строк не считается аномалией).
- Нет контрольных сумм или подписей списков.
- Нет атомарной замены файлов: `zz()` (`ipset/def.sh:126-133`) выполняет `gzip -9c > "$1.gz"` прямо в целевой файл, `zzcopy` — `cp` в целевой файл. Демон, перечитывающий хостлист по `stat`, может увидеть частично записанный файл. При ошибке чтения `LoadHostList` (`nfq2/hostlist.c:149-153`) уничтожает старый список до чтения нового, то есть список временно исчезает.
- Вероятная причина появления `-k`: на OpenWrt часто нет CA-бандла, а в списке зависимостей установщика (`common/installer.sh:654`) есть `curl`, но нет `ca-bundle`/`ca-certificates`. Это обходной костыль, а не осознанный отказ от TLS.

---

## 6. Связь с другими слабыми местами

- **Хостлисты в памяти.** На x64 одна запись `hostlist_pool` занимает ~72 байта плюс отдельная аллокация строки и бакеты uthash — суммарно ~120–140 байт на домен (`nfq2/pools.h:76-81`, `nfq2/pools.c:41-54`). Раздутый подменённый список — это дополнительная нагрузка на RAM роутера.
- **Gzip без лимита.** `nfq2/gzip.c` не ограничивает размер распакованных данных; та же проблема в Lua-функции `gunzip_file` (`lua/zapret-lib.lua:1756-1795`).
- **`LoadHostList` не сохраняет старый список при ошибке чтения** (`nfq2/hostlist.c:149-153`) — усугубляет последствия частичной записи или битого архива.

---

## 7. Рекомендации по исправлению

### 7.1. Минимальный набор (закрывает MITM)

1. Убрать `-k` из всех 7 перечисленных мест.
2. Добавить в вызовы `curl`:
   ```sh
   --proto '=https' --proto-redir '=https' --tlsv1.2
   ```
   (в дополнение к уже используемым `--fail --location`).
3. Обеспечить наличие CA на устройстве:
   - добавить `ca-bundle` (OpenWrt) / `ca-certificates` в зависимости установщика (`common/installer.sh:654`);
   - если CA-бандл недоступен — использовать `--cacert` с поставляемым файлом или `--pinnedpubkey` (SPKI-пиннинг) для конкретных хостов: github raw/releases, `antifilter.download`, `antifilter.network`, `antizapret.prostovpn.org`. Вариант с пинами не требует CA-store, но требует обновления пинов при смене сертификатов.

Пример исправленного вызова:

```sh
curl --proto '=https' --proto-redir '=https' --tlsv1.2 \
  --fail --location --max-time 120 --connect-timeout 10 --retry 4 \
  --max-filesize "$4" -o "$TMPLIST" "$1" ||
```

### 7.2. Контроль целостности содержимого

1. Считать число валидных уникальных строк после фильтрации (`ip2net`/фильтр) и отклонять обновление при резком падении относительно предыдущего (например, более чем в 2 раза).
2. Сохранять метаданные предыдущего списка (размер, число строк, дата) и писать предупреждение в лог при аномалии.
3. При отклонении оставлять старый список нетронутым.
4. Опционально — проверка контрольной суммы/подписи списка, получаемой независимым каналом (например, sha256 в GitHub Release).

### 7.3. Атомарная запись

1. В `zz()`/`zzcopy` (`ipset/def.sh:126-156`) писать во временный файл рядом с целевым и делать `mv` в целевой.
2. В `LoadHostList` (`nfq2/hostlist.c:127-160`) не уничтожать текущий пул до успешного парсинга нового списка.

### 7.4. Закрытие gzip-вектора

1. Ограничить размер распакованных данных в `z_readfile()` (`nfq2/gzip.c`) и в Lua `gunzip_file`/`gunzip_inflate` (`nfq2/lua.c:3568-3633`, `lua/zapret-lib.lua:1756-1795`).
2. В `get_antizapret_domains.sh` ограничить распаковку: `gunzip | head -c <limit>` или проверять/распаковывать потоково.

### 7.5. Порядок внедрения

1. Убрать `-k` + добавить CA/пины + `--proto`.
2. Атомарная запись (`zz`/`zzcopy`, сохранение старого пула при ошибке).
3. Проверка аномалий по числу валидных строк.
4. Лимит распаковки gzip.
5. Опционально — подпись/контрольные суммы списков.

---

## 8. Приложение: затронутые строки

```
ipset/antifilter.helper:8
ipset/get_refilter_ipsum.sh:18
ipset/get_refilter_domains.sh:18
ipset/get_reestr_resolvable_domains.sh:21
ipset/get_reestr_preresolved.sh:22
ipset/get_reestr_preresolved_smart.sh:22
ipset/get_antizapret_domains.sh:18
```

Связанные места:

```
common/installer.sh:302-325          # установка cron-обновления от root
common/installer.sh:654              # зависимости установщика: curl без ca-bundle
init.d/systemd/zapret2-list-update.service
ipset/def.sh:12                      # GZIP_LISTS=1 по умолчанию
ipset/def.sh:126-156                 # zz / zzcopy: запись без атомарной замены
ipset/def.sh:273-282                 # hup_zapret_daemons
ipset/create_ipset.sh                # применение списков в ipset/nftables/ipfw
nfq2/hostlist.c:69-71, 127-160       # загрузка gzip-хостлистов, замена пула
nfq2/gzip.c                          # z_readfile без лимита распаковки
lua/zapret-lib.lua:1756-1795         # gunzip_file: конкатенация и отсутствие лимита
```
