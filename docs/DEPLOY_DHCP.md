# Полная установка smart-dpi-vpn с нуля на мини-ПК-роутер (WAN DHCP или PPPoE)

Подробная пошаговая инструкция для нового роутера на базе мини-ПК
(x86_64, Ubuntu Server, два сетевых интерфейса). Основной вариант —
провайдер выдаёт адрес **по DHCP** (логин/пароль не нужны), он описан в
разделах 4–11. Если провайдер работает через **PPPoE** (логин и пароль из
договора), используйте вместо раздела 4 раздел **4A**, а в остальных
разделах замените WAN-интерфейс `enp2s0` на `ppp0`, как указано в 4A.
На выходе должен получиться роутер с:

- WAN-интерфейсом, получающим адрес от провайдера по DHCP;
- LAN-сетью `192.168.0.0/24` с адресом роутера `192.168.0.1`;
- собственным DHCP-сервером и DNS для LAN-клиентов;
- NAT/маршрутизацией LAN → WAN;
- установленным `zapret2` (обход DPI), Smart VPN (VLESS/Hysteria2/AWG),
  SmartDNS, `vpn-core` и `retry-relay`;
- веб-панелью **Smart DPI VPN** на `http://192.168.0.1:8090`;
- правилом, закрывающим панель со стороны WAN.

> Важно: все имена интерфейсов ниже (`enp2s0` — WAN, `enp3s0` — LAN)
> приведены для примера. На вашем железе они могут быть другими
> (`eno1`, `enp1s0`, `eth0` и т.д.). Везде подставляйте фактические имена,
> которые покажет `ip -br link`.

---

## 0. Схема и что понадобится

```
Интернет провайдера (DHCP)
          │
          │ Ethernet
          ▼
[ WAN: enp2s0 ]  ← получает IP, шлюз и DNS по DHCP
      мини-ПК с Ubuntu Server
[ LAN: enp3s0 ]  ← 192.168.0.1/24, DHCP/DNS для клиентов, панель :8090
          │
          │ Ethernet в LAN-коммутатор/роутер в режиме точки доступа
          ▼
   компьютеры, телефоны, ТВ
```

**Железо:**

- мини-ПК/тонкий клиент x86_64 с **двумя Ethernet-портами** (встроенные
  или через USB-адаптер);
- 4 ГБ RAM (минимум 2 ГБ), диск/SSD от 32 ГБ;
- USB-флешка от 4 ГБ для установки Ubuntu Server;
- монитор с HDMI/VGA и USB-клавиатура на время установки;
- два Ethernet-кабеля: WAN — к порту провайдера/ONT/модема в режиме
  bridge, LAN — к коммутатору или компьютеру;
- отдельный компьютер/ноутбук с браузером для работы с панелью.

**Что должны выдать провайдер/учётная запись:**

- активный порт Ethernet с доступом в интернет по DHCP (не PPPoE);
- при необходимости — привязка по MAC-адресу (если провайдер привязал
  старый роутер, уточните это до начала работ).

**Важно по безопасности:**

- не подключайте оба сетевых порта в одну и ту же сеть;
- панель слушает только LAN-адрес и закрывается firewall-правилом от WAN;
- Basic Auth панели передаётся открытым текстом — используйте её только
  из доверенной LAN или включите HTTPS (см. раздел 11).

---

## 1. Подготовка установочной флешки Ubuntu Server

Рекомендуемая ОС: **Ubuntu Server 26.04 LTS amd64** (подойдут также
Ubuntu Server 22.04 LTS / 24.04 LTS; проект требует Ubuntu 22.04+ или
Debian 12+).

1. Скачайте образ **Ubuntu Server LTS** (не Desktop) с `ubuntu.com`:
   `ubuntu-26.04-live-server-amd64.iso` (или актуальный LTS-выпуск).
2. Проверьте контрольную сумму скачанного ISO. На Windows:
   ```powershell
   certutil -hashfile ubuntu-26.04-live-server-amd64.iso SHA256
   ```
   Сравните с суммой на странице загрузки. На Linux/macOS:
   ```bash
   sha256sum ubuntu-26.04-live-server-amd64.iso
   ```
3. Запишите ISO на USB-флешку:
   - **Windows:** Rufus (режим GPT/UEFI) или Ventoy / balenaEtcher.
   - **Linux/macOS:**
     ```bash
     sudo dd if=ubuntu-26.04-live-server-amd64.iso of=/dev/sdX bs=4M status=progress oflag=sync
     ```
     где `/dev/sdX` — именно флешка (проверьте `lsblk`, не перепутайте с
     диском!).
4. В BIOS/UEFI мини-ПК:
   - включите режим **UEFI** и загрузку с USB;
   - отключите Secure Boot, если установщик не загружается с ним;
   - установите **Power On after AC Power Loss / Restore on AC Power Loss =
     Power On** — роутер сам поднимется после пропадания электричества;
   - отключите лишние встроенные устройства (Wi-Fi/Bluetooth/аудио), если
     они мешают, но это необязательно;
   - сохраните настройки (обычно F10).

---

## 2. Установка Ubuntu Server

Подключите монитор, клавиатуру, WAN-кабель к WAN-порту (порт к
провайдеру) и вставьте загрузочную флешку.

1. В меню GRUB выберите **Try or Install Ubuntu Server**.
2. Язык установки: рекомендуется **English** (меньше проблем с кодировкой
   и сообщениями об ошибках в консоли; сама панель поддерживает русский).
   Раскладка клавиатуры — по желанию.
3. **Choose type of install:** `Ubuntu Server` (без Docker/доп. наборов).
4. **Network configuration:**
   - найдите интерфейс, подключённый к провайдеру (WAN), оставьте ему
     `Automatic (DHCP) IPv4`;
   - второй интерфейс (LAN) на этапе установки лучше отключить/оставить
     без DHCP или выставить вручную `192.168.0.1/24` без шлюза и DNS.
     Если не уверены — оставьте как есть, всё поправим в разделе 4 через
     netplan;
   - не выключайте WAN-интерфейс: через него установщик скачает обновления
     и пакеты.
5. **Proxy / mirror:** если у вас нет доступа к стандартному зеркалу,
   укажите доступное зеркало Ubuntu или прокси; в большинстве случаев
   можно оставить по умолчанию.
6. **Storage:** `Use an entire disk` → выберите диск мини-ПК → `Set up this
   disk as LVM group` можно **не** включать (проще обычный ext4 без LVM).
   Подтвердите разметку — **все данные на диске будут удалены**.
7. **Profile setup:**
   - `Your name`: например `Router Admin`;
   - `Server name`: например `smart-router`;
   - `Username`: например `router` (не `root`);
   - пароль — сложный, сохраните его в менеджере паролей.
8. **Ubuntu Pro:** `Skip for now`.
9. **SSH setup:** отметьте **Install OpenSSH server**. Если есть
   возможность, сразу вставьте публичный SSH-ключ (`Import SSH key`).
   Парольный SSH тоже можно оставить до окончания настройки.
10. **Featured server snaps:** ничего не выбирайте (`Done`).
11. Дождитесь окончания установки, выберите **Reboot Now**, извлеките
    флешку и нажмите Enter.

После перезагрузки войдите в консоль логином и паролем пользователя
`router`.

---

## 3. Первичная настройка ОС

Обновите систему и поставьте базовые утилиты:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y git curl ca-certificates isc-dhcp-server
```

Отключите лишний шум и настройте имя/время (часовой пояс подставьте свой):

```bash
sudo hostnamectl set-hostname smart-router
sudo timedatectl set-timezone Europe/Moscow
timedatectl
```

Убедитесь, что NTP-синхронизация активна (`System clock synchronized: yes`,
`NTP service: active`).

Проверьте имена сетевых интерфейсов и их MAC-адреса:

```bash
ip -br link
```

Запишите, какой интерфейс смотрит в сторону провайдера (WAN), а какой —
в LAN. Ниже везде считаем:

- **WAN:** `enp2s0`
- **LAN:** `enp3s0`

---

## 4. Настройка сети: WAN по DHCP + статический LAN (netplan)

Ubuntu Server управляет сетью через **netplan**. В системе должен быть
один основной YAML-файл (обычно `/etc/netplan/50-cloud-init.yaml` или
`/etc/netplan/00-installer-config.yaml`).

Посмотрите, что есть:

```bash
ls -l /etc/netplan/
```

Сделайте резервную копию и оставьте только один рабочий файл (лишние
файлы, которые описывают те же интерфейсы, лучше убрать из каталога,
например в `/root/netplan-backup/`).

Пример `/etc/netplan/50-cloud-init.yaml` (замените имена интерфейсов на
свои!):

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    enp2s0:                  # WAN — провайдер, адрес по DHCP
      dhcp4: true
      dhcp6: false
    enp3s0:                  # LAN — статический адрес роутера
      dhcp4: false
      dhcp6: false
      optional: true
      addresses:
        - 192.168.0.1/24
```

Примените конфигурацию:

```bash
sudo nano /etc/netplan/50-cloud-init.yaml   # или ваш файл
sudo chmod 600 /etc/netplan/*.yaml
sudo netplan generate
sudo netplan apply
```

Проверьте результат:

```bash
ip -br addr
ip route
cat /etc/resolv.conf
ping -c 3 -I enp2s0 1.1.1.1
```

Ожидаемо:

- на `enp2s0` есть адрес от провайдера и default-маршрут через
  DHCP-шлюз (строка вида `default via 10.x.x.1 dev enp2s0 proto dhcp`);
- на `enp3s0` ровно `192.168.0.1/24`;
- `ping -I enp2s0 1.1.1.1` проходит.

Запомните DHCP-шлюз провайдера — он понадобится при установке:

```bash
ip route show default
```

> Если при `netplan apply` вы работаете по SSH через LAN-адрес, соединение
> может оборваться — это нормально, переподключитесь по новому адресу
> `192.168.0.1`. На этапе первичной настройки удобнее работать с консоли.

---

## 4A. Вариант WAN: подключение через PPPoE

PPPoE используется, когда провайдер выдаёт **логин и пароль** (обычно из
договора), а не просто DHCP. В этом случае WAN-порт физически подключается
к кабелю провайдера/ONT в режиме bridge, но IP-адрес на нём не настраивается:
адрес получает виртуальный интерфейс **`ppp0`**, который создаёт `pppd`.

### 4A.1. Подготовка netplan: WAN без DHCP, LAN статический

В `/etc/netplan/50-cloud-init.yaml` (или вашем единственном netplan-файле)
WAN-интерфейс должен быть **без адреса и без DHCP**, а LAN — как в
разделе 4:

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    enp2s0:                  # WAN-порт к провайдеру, PPPoE поднимет ppp0
      dhcp4: false
      dhcp6: false
      optional: true
    enp3s0:                  # LAN — статический адрес роутера
      dhcp4: false
      dhcp6: false
      optional: true
      addresses:
        - 192.168.0.1/24
```

Примените netplan:

```bash
sudo chmod 600 /etc/netplan/*.yaml
sudo netplan generate
sudo netplan apply
```

Проверьте, что физический интерфейс поднят (состояние `UP`, адреса может
не быть):

```bash
ip -br link
ip -br addr show enp2s0   # должно быть UP, без IPv4 — это нормально для PPPoE
```

### 4A.2. Установка и настройка PPPoE (pppd)

Установите пакет `ppp` (в нём есть `pppd`, плагин `pppoe.so` и systemd-юнит
`ppp@.service`):

```bash
sudo apt update
sudo apt install -y ppp
```

Создайте peer-конфигурацию `/etc/ppp/peers/pppoe` (замените `enp2s0`,
`LOGIN` и `PASSWORD` на свои значения; `PASSWORD` также нужен в
secrets-файлах ниже):

```bash
sudo tee /etc/ppp/peers/pppoe >/dev/null <<'EOF'
# PPPoE-подключение к провайдеру через enp2s0
user "LOGIN"
plugin pppoe.so
enp2s0
noipdefault
defaultroute
replacedefaultroute
usepeerdns
persist
holdoff 5
maxfail 0
mtu 1492
mru 1492
lcp-echo-interval 30
lcp-echo-failure 4
noauth
hide-password
EOF
sudo chmod 600 /etc/ppp/peers/pppoe
```

> `LOGIN` — имя пользователя PPPoE из договора (часто выглядит как логин
> или номер лицевого счёта). Кавычки в `user "..."` оставляйте, если в
> логине есть спецсимволы. Пароль в peer-файл **не** пишется — он лежит в
> `/etc/ppp/chap-secrets` и `/etc/ppp/pap-secrets`.

Добавьте учётные данные в оба secrets-файла (`chap-secrets` для CHAP,
`pap-secrets` для PAP — провайдер может использовать любой из них):

```bash
sudo tee -a /etc/ppp/chap-secrets >/dev/null <<'EOF'
"LOGIN" * "PASSWORD"
EOF
sudo tee -a /etc/ppp/pap-secrets >/dev/null <<'EOF'
"LOGIN" * "PASSWORD"
EOF
sudo chmod 600 /etc/ppp/chap-secrets /etc/ppp/pap-secrets
```

Формат строки: `"логин" * "пароль"` (первое поле — логин, второе `*` —
любой сервер, третье — пароль). Если в пароле есть `"` или `\`, экранируйте
их обратной косой чертой или смените пароль у провайдера на более простой
по набору символов.

Создайте drop-in, чтобы `ppp@pppoe` гарантированно поднимался до
`network-online.target` и перезапускался при обрыве:

```bash
sudo mkdir -p /etc/systemd/system/ppp@pppoe.service.d
sudo tee /etc/systemd/system/ppp@pppoe.service.d/10-network-online.conf >/dev/null <<'EOF'
[Unit]
After=systemd-networkd.service
Before=network-online.target

[Service]
Restart=always
RestartSec=3
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now ppp@pppoe.service
```

Проверьте подключение:

```bash
systemctl status ppp@pppoe.service --no-pager
journalctl -u ppp@pppoe.service -n 50 --no-pager
ip -br addr show ppp0
ip route show default
```

Ожидаемо:

- `ppp0` в состоянии `UP` и получил IPv4-адрес от провайдера;
- в `ip route show default` есть строка вида
  `default dev ppp0` **без `via ...`** (для PPPoE шлюза как отдельного
  IP нет — это нормально);
- `ping -I ppp0 1.1.1.1` проходит.

Проверьте DNS. `pppd` с `usepeerdns` получает DNS провайдера, но при
включённом `systemd-resolved` их нужно явно прописать, если
`resolvectl status ppp0` пуст:

```bash
resolvectl status ppp0
```

Если DNS не появился, задайте временный/рабочий DNS для `ppp0`:

```bash
sudo mkdir -p /etc/systemd/resolved.conf.d
sudo tee /etc/systemd/resolved.conf.d/10-pppoe-dns.conf >/dev/null <<'EOF'
[Resolve]
DNS=1.1.1.1 8.8.8.8
EOF
sudo systemctl restart systemd-resolved
getent hosts example.com
```

После установки SmartDNS (раздел 6) `install.sh` создаст свой drop-in
`90-smart-dns.conf`, и DNS переключится на локальный SmartDNS.

### 4A.3. Что поменять дальше в разделах 5–6 для PPPoE

1. В разделе 5 везде, где указан WAN-интерфейс, используйте **`ppp0`**
   вместо `enp2s0`:
   - `/etc/nftables.d/20-router-nat.nft`:
     ```nft
     table ip router {
         chain postrouting {
             type nat hook postrouting priority srcnat; policy accept;
             ip saddr 192.168.0.0/24 oifname "ppp0" counter masquerade
         }
     }
     ```
   - в `/etc/nftables.conf` в `chain FORWARD`:
     ```nft
     iifname "enp3s0" oifname "ppp0" counter accept
     ```
   - при желании добавьте в `FORWARD` до `accept` правило MSS-clamp для
     PPPoE (MTU 1492):
     ```nft
     tcp flags syn tcp option maxseg size set rt mtu
     ```
2. В разделе 6.3 запускайте установку с явным WAN-интерфейсом **`ppp0`**
   и пустым шлюзом:
   ```bash
   sudo YES=1 WAN_IF=ppp0 WAN_GW= LAN_IF=enp3s0 \
        LAN_NET=192.168.0.0/24 bash packaging/install.sh install
   ```
   (в `/etc/smart-dpi-vpn/split.env` будет `WAN_IF=ppp0` и пустой `WAN_GW=`;
   скрипты `install.sh`, `awg-hook.sh`, `vpn-restore-internet.sh` и
   панель поддерживают такой point-to-point WAN без шлюза).
3. Остальные шаги (LAN DHCP/NAT/firewall, установка zapret2, SmartDNS,
   VLESS/Hysteria2, панель) выполняются так же, как для DHCP.

### 4A.4. Если PPPoE не поднимается


| Симптом | Что проверить |
|---|---|
| `ppp@pppoe` не стартует / сразу завершается | `journalctl -u ppp@pppoe -n 80 --no-pager`; имя интерфейса в `/etc/ppp/peers/pppoe` должно совпадать с `ip -br link` (кабель в нужном порту) |
| В логе `PAP authentication failed` / `CHAP authentication failed` | Проверить логин/пароль в `/etc/ppp/chap-secrets` и `/etc/ppp/pap-secrets`, кавычки и формат `"login" * "password"`; уточнить у провайдера тип авторизации |
| Нет `ppp0` | `sudo pppd call pppoe debug nodetach` (предварительно остановить `ppp@pppoe`), смотреть вывод; проверить, что `plugin pppoe.so` загружается |
| Провайдер требует VLAN | Создать VLAN-интерфейс через netplan (`vlans: vlan100: {id: 100, link: enp2s0}`), затем в peers-файле указать `vlan100` вместо `enp2s0` |
| Провайдер привязал старый MAC | Клонировать MAC в netplan на `enp2s0` (`macaddress: xx:xx:xx:xx:xx:xx`) или уточнить привязку у провайдера |
| `ppp0` есть, но `install.sh` не находит шлюз | Это нормально для PPPoE; запускать с `WAN_IF=ppp0 WAN_GW=` (см. 4A.3), либо установщик сам распознает `ppp0` без шлюза |
| После перезагрузки сервисы не видят интернет | `systemctl status ppp@pppoe`, `ip route show default`; убедиться, что drop-in `Before=network-online.target` создан, и при необходимости `sudo systemctl restart vless-client retry-relay` |

---

## 5. Базовый роутер: LAN DHCP, IP forwarding, DNS и NAT/firewall

Эти шаги нужны **до** установки проекта: установщик ожидает, что на
машине уже включена маршрутизация, есть `/etc/dnsmasq.conf`, а LAN-клиенты
получают адреса и выходят в интернет.

### 5.1. Включить IP forwarding

```bash
echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/99-ip-forward.conf
sudo sysctl --system
sysctl net.ipv4.ip_forward     # должно быть = 1
```

### 5.2. DHCP-сервер для LAN (isc-dhcp-server)

Отредактируйте `/etc/default/isc-dhcp-server`:

```bash
sudo nano /etc/default/isc-dhcp-server
```

Оставьте:

```sh
INTERFACESv4="enp3s0"
INTERFACESv6=""
```

Отредактируйте `/etc/dhcp/dhcpd.conf` (замените `enp3s0` и подсеть при
необходимости):

```text
subnet 192.168.0.0 netmask 255.255.255.0 {
    interface enp3s0;
    range 192.168.0.101 192.168.0.250;
    option subnet-mask 255.255.255.0;
    option routers 192.168.0.1;
    option broadcast-address 192.168.0.255;
    option domain-name-servers 192.168.0.1;
    default-lease-time 600;
    max-lease-time 7200;
}
```

При желании можно добавить статические адреса для устройств:

```text
host my-pc {
    hardware ethernet aa:bb:cc:dd:ee:ff;
    fixed-address 192.168.0.152;
}
```

Запустите и включите в автозагрузку:

```bash
sudo systemctl enable --now isc-dhcp-server
sudo systemctl status isc-dhcp-server --no-pager
```

### 5.3. DNS для LAN (dnsmasq)

Создайте drop-in для dnsmasq, чтобы он слушал LAN-адрес:

```bash
sudo tee /etc/dnsmasq.d/00-router-lan.conf >/dev/null <<'EOF'
listen-address=127.0.0.1
listen-address=192.168.0.1
bind-interfaces
EOF
sudo systemctl enable dnsmasq
```

Сам `install.sh install` позже добавит в `/etc/dnsmasq.conf` нужные
`no-resolv` и `server=127.0.0.53` (через systemd-resolved). Пока можно
перезапустить dnsmasq и проверить, что он не конфликтует с
systemd-resolved:

```bash
sudo systemctl restart dnsmasq
ss -lunp | grep ':53'
```

### 5.4. NAT LAN → WAN

Создайте `/etc/nftables.d/20-router-nat.nft`:

```bash
sudo mkdir -p /etc/nftables.d
sudo tee /etc/nftables.d/20-router-nat.nft >/dev/null <<'EOF'
table ip router {
    chain postrouting {
        type nat hook postrouting priority srcnat; policy accept;
        ip saddr 192.168.0.0/24 oifname "enp2s0" counter masquerade
    }
}
EOF
```

### 5.5. Базовый firewall `/etc/nftables.conf`

Замените интерфейсы `enp3s0` (LAN) и `enp2s0` (WAN) на свои. Файл
рассчитан на Ubuntu 24.04/26.04 и nftables; **не используйте `ufw`** —
он конфликтует с этими правилами.

```bash
sudo tee /etc/nftables.conf >/dev/null <<'EOF'
#!/usr/sbin/nft -f
# Базовый firewall роутера: LAN 192.168.0.0/24, WAN enp2s0, LAN enp3s0.
# NAT LAN->WAN лежит в /etc/nftables.d/20-router-nat.nft.

include "/etc/nftables.d/*.nft"

table ip filter {
    chain INPUT {
        type filter hook input priority filter; policy drop;

        iifname "lo" counter accept
        ct state established,related counter accept

        # DHCP-запросы LAN-клиентов
        udp dport 67 counter accept

        # DNS только из LAN
        ip saddr 192.168.0.0/24 tcp dport 53 counter accept
        ip saddr 192.168.0.0/24 udp dport 53 counter accept

        # SSH только из LAN
        ip saddr 192.168.0.0/24 tcp dport 22 counter accept

        # ICMP с LAN (ограниченно)
        ip saddr 192.168.0.0/24 icmp type echo-request \
            limit rate 5/second burst 5 packets counter accept
    }

    chain FORWARD {
        type filter hook forward priority filter; policy drop;

        # LAN -> WAN (обычный интернет через провайдера)
        iifname "enp3s0" oifname "enp2s0" counter accept

        # Ответный/установленный трафик
        ct state established,related counter accept
    }

    chain OUTPUT {
        type filter hook output priority filter; policy accept;
    }
}
EOF

sudo chmod 644 /etc/nftables.conf /etc/nftables.d/20-router-nat.nft
sudo nft -f /etc/nftables.conf
sudo systemctl enable --now nftables
sudo nft list ruleset
```

> Docker при установке панели сам добавит свои цепочки/правила в
> `table ip filter`. После ручного `systemctl restart nftables` или
> перезагрузки правил, если панель перестала быть доступна, перезапустите
> Docker: `sudo systemctl restart docker`.

### 5.6. Проверка базового роутера до установки проекта

Подключите тестовый компьютер/ноутбук в LAN-порт. Он должен получить
адрес `192.168.0.101-250`, шлюз `192.168.0.1` и DNS `192.168.0.1`.

Проверьте с клиента:

```bash
ping 192.168.0.1
ping 1.1.1.1
nslookup example.com 192.168.0.1
```

Если LAN-клиент не получает адрес — проверьте:

```bash
systemctl status isc-dhcp-server --no-pager
cat /etc/default/isc-dhcp-server
nft list chain ip filter INPUT | grep 'udp dport 67'
ip -br addr show enp3s0
```

Если нет выхода в интернет — проверьте `sysctl net.ipv4.ip_forward`,
правило `masquerade` и `nft list chain ip filter FORWARD`.

---

## 6. Установка проекта на роутер

Клонируйте проект в канонический каталог `/opt/smart-dpi-vpn.src` (именно
его использует автообновление `update-project.sh`):

```bash
sudo git clone https://github.com/Death-Router/smart-dpi-vpn.git /opt/smart-dpi-vpn.src
cd /opt/smart-dpi-vpn.src
```

> Если GitHub недоступен с провайдерского DHCP-канала, скачайте архив
> репозитория на другом устройстве и распакуйте в `/opt/smart-dpi-vpn.src`
> (или позже используйте `update-project.sh --source-tar ...`). Для
> скачивания компонентов через socks VLESS можно задать
> `UPDATE_PROJECT_SOCKS=127.0.0.1:10809` после настройки VPN.

### 6.1. Проверка готовности системы

```bash
sudo bash packaging/scripts/preflight.sh
```

На первом запуске будут `MISS` по zapret2/AmneziaWG/Docker/зависимостям —
это нормально, они устанавливаются следующими шагами.

### 6.2. Базовые пакеты, zapret2, AmneziaWG, VLESS, Docker

```bash
sudo bash packaging/scripts/install-deps.sh --yes
sudo bash packaging/scripts/install-zapret2.sh --yes
sudo bash packaging/scripts/install-amneziawg.sh --yes
sudo bash packaging/scripts/install.sh vless
sudo bash packaging/scripts/install-docker.sh --yes
```

Пояснения:

- `install-deps.sh` ставит `nftables`, `conntrack`, `curl`, `dnsutils`,
  `iptables`, `dnsmasq`, `systemd-resolved`, `ca-certificates`.
- `install-zapret2.sh` скачивает zapret2 в `/opt/zapret2` и создаёт
  `zapret2.service`. Если GitHub заблокирован, скачайте архив на другом
  устройстве и выполните:
  `sudo bash packaging/scripts/install-zapret2.sh --yes --archive /путь/zapret2.zip`.
- `install-amneziawg.sh` не обязателен, если вы планируете использовать
  только VLESS/Hysteria2 через `vless-client`, но установить его полезно
  для AWG-конфигураций. Скрипт ставит userspace-версию, без DKMS.
- `install.sh vless` ставит `sing-box` в `/opt/sing-box` (с проверкой
  sha256; при блокировке GitHub — пробует socks `127.0.0.1:10809`).
- `install-docker.sh` ставит Docker Engine и Compose v2.

Проверьте, что всё встало:

```bash
sudo bash packaging/scripts/preflight.sh
```

Должно быть `MISS=0` (или только предупреждения, не мешающие работе).

### 6.3. Установка роутерной части

Установщик сам определит WAN-интерфейс (по default-маршруту), DHCP-шлюз,
LAN-интерфейс по адресу `192.168.0.1` и подсеть. Можно запустить просто:

```bash
sudo bash packaging/install.sh install
```

Для детерминированной установки (например, если в системе несколько
интерфейсов) задайте параметры явно:

```bash
# DHCP-провайдер: подставьте свой шлюз из: ip route show default
sudo YES=1 WAN_IF=enp2s0 WAN_GW=10.23.45.1 LAN_IF=enp3s0 \
     LAN_NET=192.168.0.0/24 bash packaging/install.sh install

# PPPoE-провайдер: WAN_IF=ppp0, шлюза нет (см. раздел 4A)
sudo YES=1 WAN_IF=ppp0 WAN_GW= LAN_IF=enp3s0 \
     LAN_NET=192.168.0.0/24 bash packaging/install.sh install
```

Что делает `install.sh install`:

- сохраняет снимок текущих конфигов в `/var/backups/smart-dpi-vpn/`;
- создаёт `/etc/smart-dpi-vpn/split.env` с `WAN_IF`, `WAN_GW`, `LAN_IF`,
  `LAN_NET`;
- ставит скрипты/юниты `retry-relay`, `retry-relay-watchdog`, `vpn-core`,
  `vpn-dns-proxy`, `smart-dns`, `vless-client`, `amneziawg`;
- добавляет `include "/etc/nftables.d/*.nft"` в `/etc/nftables.conf`
  (если его ещё нет) и создаёт таблицу `inet awg_split`;
- настраивает `dnsmasq -> systemd-resolved -> SmartDNS` (или резервную
  цепочку `resolved -> DoT`);
- ставит SmartDNS `/opt/smartdns/smartdns` (если ещё не установлен) и
  вызывает `dns-config.py init` — активирует профиль DNS по умолчанию;
- включает `nftables.service` и `panel-guard` (пока панели нет — no-op).

Проверьте `split.env`:

```bash
cat /etc/smart-dpi-vpn/split.env
```

Ожидаемо:

```sh
WAN_IF=enp2s0
LAN_IF=enp3s0
WAN_GW=10.23.45.1
LAN_NET=192.168.0.0/24
```

> Если провайдер поменяет DHCP-шлюз на другой (бывает редко), обновите
> `WAN_GW` в `/etc/smart-dpi-vpn/split.env` или просто перезапустите
> `sudo bash packaging/install.sh install` — он пересоздаст файл.

### 6.4. Установка веб-панели

```bash
sudo bash packaging/scripts/install-panel.sh --yes \
     --bind 192.168.0.1 --port 8090
```

Установщик:

- соберёт Docker-образ `smart-dpi-vpn:latest` (или возьмёт готовый tar
  через `--image-tar` — см. ниже);
- создаст `/opt/smart-dpi-vpn`, `.env`, `docker-compose.yml`, `secrets/`;
- сгенерирует пароль администратора (24 символа) и запишет его в
  `/opt/smart-dpi-vpn/secrets/web_password` (chmod 600);
- поднимет контейнер и дождётся статуса `healthy` (до 300 с);
- применит правило `panel-guard`, закрывающее порт `8090` на WAN.

Можно задать свой пароль (12–128 символов):

```bash
sudo bash packaging/scripts/install-panel.sh --yes \
     --bind 192.168.0.1 --port 8090 --password 'ВашДлинныйПароль123'
```

Покажите пароль:

```bash
sudo cat /opt/smart-dpi-vpn/secrets/web_password
echo
```

Проверьте панель:

```bash
P=$(sudo cat /opt/smart-dpi-vpn/secrets/web_password)
curl -sS -u "admin:$P" http://192.168.0.1:8090/api/version
docker ps
sudo /usr/local/sbin/panel-guard.sh check
echo "panel-guard rc=$?"
```

В браузере на LAN-компьютере откройте:
**`http://192.168.0.1:8090`**, логин `admin`, пароль из
`/opt/smart-dpi-vpn/secrets/web_password`.

> Если сборка панели не проходит из-за фильтрации pip/apt/Docker Hub,
> создайте `/etc/default/smart-dpi-update` с `PIP_INDEX_URL`,
> `PIP_TRUSTED_HOST`, `APT_MIRROR`, `HTTPS_PROXY`/`HTTP_PROXY`, затем
> повторите `install-panel.sh`. Для полностью офлайн-установки соберите
> образ на другой машине (`docker save -o smart-dpi-panel.tar ...`) и
> установите с `--image-tar /путь/smart-dpi-panel.tar`.

---

## 7. Первичная настройка панели

### 7.1. Проверить сервисы

В панели откройте раздел **Служебные**/статус (или выполните на роутере):

```bash
sudo bash packaging/install.sh status
systemctl is-active retry-relay vpn-core.timer vpn-dns-proxy smart-dns zapret2 docker
```

### 7.2. Добавить VPN-серверы (Smart VPN → Серверы)

1. В панели перейдите во вкладку **Smart VPN** → раздел **Серверы** /
   **Источники**.
2. Нажмите добавление источника и укажите один из вариантов:
   - **подписка** `https://...` (Xray JSON-список или Clash/Mihomo YAML с
     VLESS/REALITY/WS/Hysteria2);
   - **ручная ссылка** `vless://...`;
   - **AmneziaWG `.conf`** (файл конфигурации).
3. Если подписка требует HWID/устройство — укажите его в поле HWID.
4. Сохраните источник и нажмите **Обновить/Проверить**. Серверы
   появятся в таблице; для подписок серверы старше 14 дней без
   обновления помечаются `<missing>` и затем удаляются (tombstone).
5. Выберите подходящий сервер и нажмите **Подключить** (сделать
   активным). Панель сама выберет транспорт:
   - VLESS/Hysteria2 → `vless-client` (sing-box, TUN `vless0`);
   - AmneziaWG `.conf` → `amneziawg` (TUN `awg0`).
6. Проверьте туннель на роутере (пример для VLESS/Hysteria2):

```bash
systemctl is-active vless-client
cat /var/lib/smart-dpi-vpn/vless/active
cat /var/lib/smart-dpi-vpn/vless/outbound.json
curl -sS -m 8 --socks5-hostname 127.0.0.1:10809 https://api.ipify.org; echo
```

Для AWG:

```bash
systemctl is-active amneziawg
awg show awg0 latest-handshakes
curl -s -o /dev/null -w '%{http_code}\n' --interface awg0 https://www.telegram.org/
```

### 7.3. DNS (SmartDNS)

После `install.sh install` уже активен первый профиль DNS из реестра
(обычно Yandex DNS). В панели откройте раздел **DNS**:

1. Выберите профиль (Yandex, Cloudflare, Google, Quad9 или добавьте свой
   DoT/DoH/DoQ/DoH3 с `host_ip` / SPKI pin при необходимости).
2. Нажмите **Проверить** (кнопка проверки профиля), затем **Активировать**.
3. Проверьте на роутере и с LAN-клиента:

```bash
dig +short @127.0.0.1 example.com
dig +short @192.168.0.1 google.com
systemctl is-active smart-dns
```

SmartDNS слушает `127.0.0.1:5300`, `dnsmasq` на `192.168.0.1:53` передаёт
запросы в `systemd-resolved`/SmartDNS. LAN-клиенты получают DNS
`192.168.0.1` по DHCP.

### 7.4. Пресеты zapret2

1. Откройте вкладку **Zapret2** / **Пресеты**.
2. Добавьте пресеты:
   - через **Проверить/обновить удалённые источники** (Zapret2 GUI,
     Magisk Zapret2, ZUI, YouTube & Discord), либо
   - импортом ZIP-архива с папками `presets/`, `lua/`, `bin/`, `lists/`.
3. Выберите нужный пресет (например, рабочий для вашего провайдера),
   проверьте его кнопкой **Проверить** и примените **Применить**.
4. Проверьте, что `zapret2` работает:

```bash
systemctl is-active zapret2
journalctl -u zapret2 -n 30 --no-pager
```

### 7.5. Проверка VPN и обхода

- На LAN-компьютере `https://myip.ru` должен показывать либо IP
  провайдера (для direct-трафика), либо IP VPN-выхода для сервисов,
  ушедших в туннель.
- `sudo bash packaging/install.sh check` — должен быть `PASS=22 FAIL=0`
  для VLESS или `PASS=25 FAIL=0` для AWG (после того как активный сервер
  появился и `vpn-core.timer` записал endpoint в `nozapret`; иногда нужно
  подождать 10–60 секунд и повторить).
- `sudo /usr/local/sbin/panel-guard.sh check` — код возврата `0`.
- `docker ps` — контейнер `smart-dpi-vpn` в статусе `healthy`.

---

## 8. Итоговый чек-лист приёмки

Выполните на роутере:

```bash
sudo bash packaging/install.sh check
sudo bash packaging/install.sh status
sudo /usr/local/sbin/panel-guard.sh check; echo guard_rc=$?
docker ps
systemctl is-active nftables dnsmasq smart-dns retry-relay vpn-core.timer vpn-dns-proxy
cat /etc/smart-dpi-vpn/split.env
ip -br addr
ip route
```

На LAN-клиенте:

- получен адрес `192.168.0.101–250`, шлюз и DNS `192.168.0.1`;
- открывается `http://192.168.0.1:8090` (логин `admin`);
- работает DNS и обычный интернет;
- работают заблокированные ресурсы (через zapret2/VPN);
- при активном VLESS/Hysteria2 `curl --socks5-hostname 127.0.0.1:10809 https://api.ipify.org`
  на роутере возвращает IP VPN-выхода.

---

## 9. Обновление, бэкапы и обслуживание

### Обновление проекта

```bash
# по конкретному коммиту (рекомендуется)
sudo /usr/local/sbin/update-project.sh --sha <40-символьный-sha>
# или по ветке main
sudo /usr/local/sbin/update-project.sh --ref main
```

Скрипт скачает архив с GitHub, обновит `/opt/smart-dpi-vpn.src`,
выполнит `install.sh install` и пересоберёт панель. Лог:
`/var/log/smart-dpi-project-update.log`. Есть офлайн-варианты
`--source-tar`, `--image-tar`, `--skip-panel`; параметры прокси/зеркал
берутся из `/etc/default/smart-dpi-update`.

### Бэкап

- Основная БД: `/var/lib/zapret2/zapret2.sqlite3` (SQLite schema v8,
  VPN-серверы, источники, настройки, DNS, пресеты).
- Автоматические/ручные бэкапы: `/var/backups/smart-dpi-vpn/`;
  `prune-old-backups.sh` оставляет 3 последних SQLite-снапшота и по 7
  остальных.
- Секреты: `/opt/smart-dpi-vpn/secrets/web_password` и `/etc/smart-dpi-vpn/`.
- Сделать снимок БД вручную:
  ```bash
  ts=$(date +%Y%m%d-%H%M%S)
  sudo python3 - <<PY
  import sqlite3
  src = sqlite3.connect("/var/lib/zapret2/zapret2.sqlite3")
  dst = sqlite3.connect("/var/backups/smart-dpi-vpn/zapret2-manual-$ts.sqlite3")
  src.backup(dst); dst.close(); src.close()
  PY
  ```

### Если сменился DHCP-шлюз провайдера

```bash
ip route show default
sudo nano /etc/smart-dpi-vpn/split.env     # обновить WAN_GW=
# или повторить: sudo bash packaging/install.sh install
```

### Полезные команды

```bash
sudo bash packaging/install.sh stop      # остановить туннель и сервисы
sudo bash packaging/install.sh start     # запустить обратно
sudo bash packaging/install.sh status
sudo bash packaging/install.sh check
journalctl -u retry-relay -n 50 --no-pager
journalctl -u vpn-core -n 50 --no-pager
journalctl -u smart-dns -n 50 --no-pager
journalctl -u vless-client -n 50 --no-pager
```

---

## 10. Частые проблемы и решения

| Симптом | Что проверить / сделать |
|---|---|
| WAN не получает IP по DHCP | `ip -br addr`, `networkctl status enp2s0`, `journalctl -u systemd-networkd -n 50`; кабель в правильный порт, порт провайдера активен, при привязке по MAC — клонировать MAC в netplan (`macaddress: ...`) |
| LAN-клиент не получает адрес | `systemctl status isc-dhcp-server`, `INTERFACESv4` в `/etc/default/isc-dhcp-server`, в `nftables.conf` разрешён `udp dport 67`, `ip_forward=1` |
| С LAN нет интернета, а с роутера есть | `sysctl net.ipv4.ip_forward`; в `nftables` правило `LAN→WAN` и `masquerade`; правильный `WAN_IF`/`LAN_IF` |
| `install.sh install` не находит шлюз | Проверить `ip route show default`; DHCP-шлюз должен быть `via ...`; при необходимости задать `WAN_GW=...` явно |
| Панель не открывается с LAN | `docker ps`, `docker logs smart-dpi-vpn`, `cat /opt/smart-dpi-vpn/.env` (`WEB_BIND/WEB_PORT`), `ss -lntp \| grep 8090`, `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/` |
| Панель открывается с WAN (не должна) | `sudo /usr/local/sbin/panel-guard.sh apply`, `sudo /usr/local/sbin/panel-guard.sh check`; проверить `WAN_IF` в `split.env` |
| Панель перестала работать после `systemctl restart nftables` | `sudo systemctl restart docker` (Docker пересоздаст свои цепочки) |
| Нет DNS с LAN | `dig @192.168.0.1 example.com`, `dig @127.0.0.1 example.com`; `systemctl is-active dnsmasq smart-dns`; в панели DNS активировать профиль |
| Не ставится SmartDNS/VLESS/zapret2 с GitHub | Проверить доступ в интернет; использовать `--archive`/`--file` после скачивания на другом устройстве; после настройки VLESS можно задать `UPDATE_PROJECT_SOCKS=127.0.0.1:10809` |
| Сборка панели падает на pip/apt | Задать зеркала/прокси в `/etc/default/smart-dpi-update`, повторить `install-panel.sh`; либо установить из готового `--image-tar` |
| `install.sh check` падает на туннеле | Убедиться, что в панели выбран активный сервер; подождать 10–60 с (`vpn-core.timer` обновляет endpoint); `journalctl -u vless-client`/`awg show` |
| Забились логи/диск | Установщик ставит ограничение journald (`SystemMaxUse=200M`, `RuntimeMaxUse=50M`); проверить `df -h`, при необходимости `docker system prune` |

---

## 11. Дополнительная безопасность и HTTPS

- Смените/храните надёжный пароль панели; он лежит в
  `/opt/smart-dpi-vpn/secrets/web_password` (доступ только root).
- SSH оставьте только из LAN (в шаблоне firewall уже так). После
  настройки SSH-ключа можно отключить вход по паролю в
  `/etc/ssh/sshd_config.d/`: `PasswordAuthentication no`.
- Панель по умолчанию на HTTP, Basic Auth — только для доверенной LAN.
  Для HTTPS выпустите самоподписанный сертификат и переустановите панель:
  ```bash
  sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -subj "/CN=smart-dpi-vpn" \
    -keyout /etc/smart-dpi-vpn.key -out /etc/smart-dpi-vpn.crt
  sudo bash packaging/scripts/install-panel.sh --yes \
    --bind 192.168.0.1 --port 8090 \
    --tls-cert /etc/smart-dpi-vpn.crt --tls-key /etc/smart-dpi-vpn.key
  ```
  После этого панель доступна по `https://192.168.0.1:8090`.
- Не открывайте порты панели/SSH на WAN; правило `panel-guard` должно
  возвращать rc 0.
- Проверяйте обновления через `/usr/local/sbin/update-project.sh` и
  делайте бэкап SQLite перед крупными изменениями.

---

## 12. Другие типы подключения WAN

- **PPPoE** — см. подробный раздел **4A**: `pppd`, peer-файл, secrets,
  `ppp0`, запуск `install.sh` с `WAN_IF=ppp0 WAN_GW=`.
- **Статический IP** — настройте адрес, шлюз и DNS на WAN-интерфейсе в
  netplan вручную и передайте `WAN_IF=... WAN_GW=...` при установке.
- **L2TP/PPTP/другие туннели** — поднимите отдельный интерфейс штатными
  средствами Ubuntu и убедитесь, что default-маршрут идёт через него;
  при наличии шлюза укажите `WAN_GW`, при point-to-point — пустой
  `WAN_GW` и WAN-интерфейс вида `ppp*`.
