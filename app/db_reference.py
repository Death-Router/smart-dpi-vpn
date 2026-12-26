"""Seed справочников nfqws2 для SQLite-схемы.

Данные соответствуют nfqws2 v1.0.9 (lua_compat_ver 6) и нашим 546 пресетам.
"""
from __future__ import annotations

import sqlite3
from typing import Any

SOURCE_VERSION = "nfqws2 v1.0.9 / lua_compat_ver 6"


def _opt(
    name: str,
    group: str,
    scope: str,
    kind: str,
    desc: str,
    *,
    domain: str | None = None,
    default: str | None = None,
    repeatable: int = 0,
    structural: int = 0,
    notes: str = "",
) -> dict[str, Any]:
    return {
        "name": name,
        "group_name": group,
        "scope": scope,
        "value_kind": kind,
        "value_domain_id": domain,
        "default_value": default,
        "repeatable": repeatable,
        "is_structural": structural,
        "description": desc,
        "notes": notes,
        "source_version": SOURCE_VERSION,
    }


VALUE_DOMAINS: list[dict[str, Any]] = [
    {"id": "payload_types", "title": "Типы пейлоадов nfqws2", "description": "Значения --payload и --payload-disable"},
    {"id": "l7_protocols", "title": "L7-протоколы потока", "description": "Значения --filter-l7"},
    {"id": "range_modes", "title": "Режимы счётчиков conntrack", "description": "Значения для --in-range/--out-range"},
    {"id": "l3_versions", "title": "Версии L3-протокола", "description": "Значения --filter-l3"},
]

VALUE_DOMAIN_ITEMS: list[tuple[str, str, str, str, int]] = [
    # domain, value, label, description, sort_order
    ("l3_versions", "ipv4", "IPv4", "Только IPv4", 10),
    ("l3_versions", "ipv6", "IPv6", "Только IPv6", 20),
    ("range_modes", "a", "always", "Ограничение не действует — всегда", 10),
    ("range_modes", "x", "never", "Никогда — полностью отключить", 20),
    ("range_modes", "n", "packet", "Номер пакета", 30),
    ("range_modes", "d", "data packet", "Номер пакета с данными", 40),
    ("range_modes", "b", "byte", "Байтовая позиция переданных данных", 50),
    ("range_modes", "s", "sequence start", "TCP relative sequence начала пакета", 60),
    ("range_modes", "p", "sequence payload", "TCP relative sequence верхней границы пейлоада", 70),
    # L7 flow protocols
    ("l7_protocols", "all", "all", "Любой поток", 10),
    ("l7_protocols", "unknown", "unknown", "Неизвестный протокол", 20),
    ("l7_protocols", "known", "known", "Любой известный протокол", 30),
    ("l7_protocols", "http", "http", "HTTP/1.1, HTTP/2", 40),
    ("l7_protocols", "tls", "tls", "TLS", 50),
    ("l7_protocols", "xmpp", "xmpp", "XMPP", 60),
    ("l7_protocols", "mtproto", "mtproto", "Telegram MTProto", 70),
    ("l7_protocols", "bt", "bt", "BitTorrent", 80),
    ("l7_protocols", "quic", "quic", "QUIC", 90),
    ("l7_protocols", "wireguard", "wireguard", "WireGuard", 100),
    ("l7_protocols", "dht", "dht", "BitTorrent DHT", 110),
    ("l7_protocols", "utp_bt", "utp_bt", "uTP BitTorrent", 120),
    ("l7_protocols", "discord", "discord", "Discord", 130),
    ("l7_protocols", "stun", "stun", "STUN", 140),
    ("l7_protocols", "dns", "dns", "DNS", 150),
    ("l7_protocols", "dtls", "dtls", "DTLS", 160),
    # payload types
    ("payload_types", "all", "all", "Любой пейлоад", 10),
    ("payload_types", "unknown", "unknown", "Неизвестный", 20),
    ("payload_types", "known", "known", "Любой известный (не empty/unknown)", 30),
    ("payload_types", "empty", "empty", "Пустой пакет", 40),
    ("payload_types", "ipv4", "ipv4", "Вложенный IPv4 (ICMP)", 50),
    ("payload_types", "ipv6", "ipv6", "Вложенный IPv6 (ICMP)", 60),
    ("payload_types", "icmp", "icmp", "ICMP", 70),
    ("payload_types", "http_req", "http_req", "HTTP-запрос", 80),
    ("payload_types", "http_reply", "http_reply", "HTTP-ответ", 90),
    ("payload_types", "tls_client_hello", "tls_client_hello", "TLS ClientHello", 100),
    ("payload_types", "tls_server_hello", "tls_server_hello", "TLS ServerHello", 110),
    ("payload_types", "dtls_client_hello", "dtls_client_hello", "DTLS ClientHello", 120),
    ("payload_types", "dtls_server_hello", "dtls_server_hello", "DTLS ServerHello", 130),
    ("payload_types", "quic_initial", "quic_initial", "QUIC Initial", 140),
    ("payload_types", "wireguard_initiation", "wireguard_initiation", "WireGuard handshake initiation", 150),
    ("payload_types", "wireguard_response", "wireguard_response", "WireGuard handshake response", 160),
    ("payload_types", "wireguard_cookie", "wireguard_cookie", "WireGuard cookie", 170),
    ("payload_types", "wireguard_keepalive", "wireguard_keepalive", "WireGuard keepalive", 180),
    ("payload_types", "wireguard_data", "wireguard_data", "WireGuard data", 190),
    ("payload_types", "dht", "dht", "DHT", 200),
    ("payload_types", "discord_ip_discovery", "discord_ip_discovery", "Discord IP discovery", 210),
    ("payload_types", "stun", "stun", "STUN", 220),
    ("payload_types", "xmpp_stream", "xmpp_stream", "XMPP stream", 230),
    ("payload_types", "xmpp_starttls", "xmpp_starttls", "XMPP STARTTLS", 240),
    ("payload_types", "xmpp_proceed", "xmpp_proceed", "XMPP proceed", 250),
    ("payload_types", "xmpp_features", "xmpp_features", "XMPP features", 260),
    ("payload_types", "dns_query", "dns_query", "DNS query", 270),
    ("payload_types", "dns_response", "dns_response", "DNS response", 280),
    ("payload_types", "mtproto_initial", "mtproto_initial", "MTProto initial", 290),
    ("payload_types", "bt_handshake", "bt_handshake", "BitTorrent handshake", 300),
    ("payload_types", "utp_bt_handshake", "utp_bt_handshake", "uTP BitTorrent handshake", 310),
]

WINWS2_SOURCE_OPTIONS: list[dict[str, Any]] = [
    {
        "name": "wf-tcp-out",
        "action": "drop",
        "maps_to_option_id": None,
        "description": "WinDivert: исходящие TCP-порты для перехвата (Windows). В nfqws2 отсутствует, удаляется конвертером.",
        "notes": "Встречается в 448 исходных пресетах; после конвертации нет.",
        "source_version": SOURCE_VERSION,
    },
    {
        "name": "wf-udp-out",
        "action": "drop",
        "maps_to_option_id": None,
        "description": "WinDivert: исходящие UDP-порты для перехвата. В nfqws2 отсутствует.",
        "notes": "Встречается в 446 исходных пресетах.",
        "source_version": SOURCE_VERSION,
    },
    {
        "name": "wf-raw-part",
        "action": "map",
        "maps_to_option_id": None,
        "description": "WinDivert: часть raw-фильтра. Конвертер аппроксимирует через --out-range/--payload по типу трафика.",
        "notes": "Встречается в 360 исходных пресетах; целевые опции подбираются таблицей конвертера.",
        "source_version": SOURCE_VERSION,
    },
    {
        "name": "wf-tcp-in",
        "action": "drop",
        "maps_to_option_id": None,
        "description": "WinDivert: входящие TCP-порты для перехвата. В nfqws2 отсутствует.",
        "notes": "Встречается в 20 исходных пресетах.",
        "source_version": SOURCE_VERSION,
    },
    {
        "name": "wf-udp-in",
        "action": "drop",
        "maps_to_option_id": None,
        "description": "WinDivert: входящие UDP-порты для перехвата. В nfqws2 отсутствует.",
        "notes": "Встречается в 18 исходных пресетах.",
        "source_version": SOURCE_VERSION,
    },
    {
        "name": "wf-tcp-empty",
        "action": "drop",
        "maps_to_option_id": None,
        "description": "WinDivert: перехват пустых TCP ACK. В nfqws2 отсутствует.",
        "notes": "Встречается в 6 исходных пресетах.",
        "source_version": SOURCE_VERSION,
    },
]

NFQWS2_OPTIONS: list[dict[str, Any]] = [
    # --- general ---
    _opt("config-file", "general", "config-file", "path",
         "Чтение опций из файла: @<config_file> или $<config_file>; должен быть единственным аргументом."),
    _opt("debug", "general", "global", "debug_spec",
         "Писать debug-лог: 0 | 1 | syslog | @<filename> (в Android-сборке также android).", default="0"),
    _opt("version", "general", "global", "flag", "Вывести версию и выйти."),
    _opt("dry-run", "general", "global", "flag",
         "Проверить параметры и наличие файлов и выйти; Lua-скрипты не проверяет."),
    _opt("comment", "general", "global", "string", "Произвольный текст, игнорируется парсером."),
    _opt("intercept", "general", "global", "bool",
         "Разрешить перехват (0/1); при 0 выполняются lua-init и процесс завершается без NFQUEUE.", default="1"),
    _opt("interpreter", "general", "global", "flag",
         "Режим Lua-интерпретатора: отключает sandbox, смену uid и перехват (implies --intercept=0)."),
    _opt("qnum", "general", "global", "int",
         "Номер очереди NFQUEUE в Linux."),
    _opt("daemon", "general", "global", "flag", "Демонизироваться (уйти в фон)."),
    _opt("chdir", "general", "global", "path_optional",
         "Сменить рабочую директорию; без значения — каталог исполняемого файла (EXEDIR)."),
    _opt("pidfile", "general", "global", "path", "Записать PID в файл."),
    _opt("user", "general", "global", "string",
         "Сбросить привилегии на uid/gid пользователя с указанным именем."),
    _opt("uid", "general", "global", "string",
         "Сбросить привилегии на числовые uid[:gid1,gid2,...]."),
    _opt("bind-fix4", "general", "global", "flag",
         "Исправление выбора исходящего интерфейса для генерируемых IPv4-пакетов при policy routing."),
    _opt("bind-fix6", "general", "global", "flag",
         "То же для генерируемых IPv6-пакетов."),
    _opt("fwmark", "general", "global", "uint_hex",
         "Mark для генерируемых пакетов (int или 0xHEX), чтобы не зациклить их через NFQUEUE.",
         default="0x40000000"),
    _opt("ctrack-timeouts", "general", "global", "timeout_spec",
         "Таймауты внутреннего conntrack: S:E:F[:U] — TCP SYN : ESTABLISHED : FIN : UDP, секунды.",
         default="60:300:60:60"),
    _opt("ctrack-disable", "general", "global", "bool",
         "1 или без значения отключает внутренний conntrack."),
    _opt("payload-disable", "general", "global", "payload_list",
         "Отключить распознавание указанных типов пейлоадов; без аргумента — всех.",
         domain="payload_types"),
    _opt("server", "general", "global", "bool",
         "Серверный режим: меняет трактовку направления и src/dst IP/порта для входящих соединений."),
    _opt("ipcache-lifetime", "general", "global", "int",
         "Время жизни кэша hop count/доменов, секунды; 0 — без ограничения.", default="7200"),
    _opt("ipcache-hostname", "general", "global", "bool",
         "1 или без аргумента — кэшировать IP→hostname для стратегий нулевой фазы."),
    _opt("reasm-disable", "general", "global", "payload_list",
         "Отключить сборку фрагментов для tls_client_hello / quic_initial; без аргумента — для всего.",
         domain="payload_types"),
    # --- desync engine init ---
    _opt("writable", "engine-init", "global", "path_optional",
         "Создать writable-каталог для Lua и передать путь в env WRITABLE; допускается только один каталог."),
    _opt("blob", "engine-init", "global", "blob_spec",
         "Загрузить blob в Lua-переменную: <item_name>:[+ofs]@<filename>|0xHEX. Можно повторять."),
    _opt("lua-init", "engine-init", "global", "lua_load",
         "Выполнить Lua-код один раз при старте: @<filename> или inline-строка; поддерживается .gz. Можно повторять."),
    _opt("lua-gc", "engine-init", "global", "int",
         "Интервал принудительного GC Lua в секундах (при приходе пакета); 0 отключает.", default="60"),
    # --- multi-strategy / profile ---
    _opt("new", "profile", "structural", "flag",
         "Начало нового профиля; опционально --new=<name>. Не хранится как директива.", structural=1),
    _opt("skip", "profile", "profile", "flag", "Не использовать этот профиль."),
    _opt("name", "profile", "structural", "string",
         "Установить имя профиля. Хранится в strategies.name, не как директива.", structural=1),
    _opt("template", "profile", "profile", "string_optional",
         "Объявить профиль шаблоном (должен быть именован, иначе бесполезен)."),
    _opt("cookie", "profile", "profile", "string_optional",
         "Установить desync.cookie, передаваемое каждому инстансу этого профиля."),
    _opt("import", "profile", "profile", "string",
         "Скопировать настройки из шаблона в текущий профиль с полным замещением."),
    _opt("filter-l3", "profile", "profile", "enum_list",
         "Фильтр профиля по версии IP-протокола: ipv4|ipv6, можно несколько через запятую.",
         domain="l3_versions", repeatable=0),
    _opt("filter-tcp", "profile", "profile", "port_spec",
         "TCP-порты/диапазоны или *; ~ — отрицание; список через запятую. Если задан только он, остальные типы запрещены.",
         repeatable=1),
    _opt("filter-udp", "profile", "profile", "port_spec",
         "UDP-порты/диапазоны или *; ~ — отрицание; список через запятую.",
         repeatable=1),
    _opt("filter-icmp", "profile", "profile", "icmp_spec",
         "ICMP type[:code] или * через запятую; без code — любой code.", repeatable=1),
    _opt("filter-ipp", "profile", "profile", "int_list",
         "Номера raw IP-протоколов (proto) через запятую или *.", repeatable=1),
    _opt("filter-l7", "profile", "profile", "enum_list",
         "Протоколы потока через запятую: all unknown known http tls dtls quic wireguard dht discord stun xmpp dns mtproto bt utp_bt.",
         domain="l7_protocols", repeatable=1),
    _opt("filter-ssid", "profile", "profile", "csv_list",
         "Фильтр профиля по Wi-Fi SSID (список через запятую).", repeatable=1),
    _opt("filter-ssid-neg", "profile", "profile", "bool", "Инвертировать SSID-фильтр."),
    _opt("filter-mark", "profile", "profile", "mark_mask",
         "Фильтр профиля по fwmark пакета: mark[/mask], decimal или 0xHEX."),
    _opt("ipset", "profile", "profile", "path",
         "Включающий список IP/CIDR из файла (IPv4+IPv6, gzip); можно несколько.",
         repeatable=1),
    _opt("ipset-ip", "profile", "profile", "ip_list",
         "Включающий фиксированный список IP/подсетей через запятую.", repeatable=1),
    _opt("ipset-exclude", "profile", "profile", "path",
         "Исключающий список IP/CIDR из файла (IPv4+IPv6, gzip).", repeatable=1),
    _opt("ipset-exclude-ip", "profile", "profile", "ip_list",
         "Исключающий фиксированный список IP/подсетей через запятую.", repeatable=1),
    _opt("hostlist", "profile", "profile", "path",
         "Включающий список доменов из файла; поддомены применяются автоматически; gzip; можно несколько.",
         repeatable=1),
    _opt("hostlist-domains", "profile", "profile", "domain_list",
         "Включающий фиксированный список доменов через запятую.", repeatable=1),
    _opt("hostlist-exclude", "profile", "profile", "path",
         "Исключающий список доменов из файла; поддомены применяются автоматически.", repeatable=1),
    _opt("hostlist-exclude-domains", "profile", "profile", "domain_list",
         "Исключающий фиксированный список доменов через запятую.", repeatable=1),
    _opt("hostlist-auto", "profile", "profile", "path",
         "Автоматически пополняемый по обратной связи включающий hostlist.",
         repeatable=1),
    _opt("hostlist-auto-fail-threshold", "profile", "profile", "int",
         "Автолист: количество неудач подряд для занесения домена.", default="3"),
    _opt("hostlist-auto-fail-time", "profile", "profile", "int",
         "Автолист: максимальное время между неудачами без сброса счётчика, сек.", default="60"),
    _opt("hostlist-auto-retrans-threshold", "profile", "profile", "int",
         "Автолист: количество TCP-ретрансмиссий в сеансе для фиксации неудачи.", default="3"),
    _opt("hostlist-auto-retrans-maxseq", "profile", "profile", "int",
         "Автолист: исходящий relative sequence, после которого детект неудачи прекращается.", default="32768"),
    _opt("hostlist-auto-retrans-reset", "profile", "profile", "bool",
         "Автолист: посылать RST ретрансмиттеру, чтобы прекратить долгое ожидание.", default="1"),
    _opt("hostlist-auto-incoming-maxseq", "profile", "profile", "int",
         "Автолист: входящий relative sequence, после которого неудача считается опровергнутой.", default="4096"),
    _opt("hostlist-auto-udp-out", "profile", "profile", "int",
         "Автолист: UDP-неудача — отправлено не менее N пакетов.", default="4"),
    _opt("hostlist-auto-udp-in", "profile", "profile", "int",
         "Автолист: UDP-неудача — получено не более N пакетов.", default="1"),
    _opt("hostlist-auto-debug", "profile", "profile", "path",
         "Отдельный debug-лог автолиста (глобальный параметр)."),
    # --- Lua packet pass mode ---
    _opt("payload", "in-profile", "in_profile", "payload_list",
         "Тип(ы) пейлоада для последующих --lua-desync: all, unknown, empty, known или список. По умолчанию all.",
         domain="payload_types", default="all"),
    _opt("out-range", "in-profile", "in_profile", "range_spec",
         "Диапазон счётчиков conntrack для исходящего направления для последующих --lua-desync. По умолчанию a.",
         domain="range_modes", default="a"),
    _opt("in-range", "in-profile", "in_profile", "range_spec",
         "Диапазон счётчиков conntrack для входящего направления для последующих --lua-desync. По умолчанию x.",
         domain="range_modes", default="x"),
    # --- Lua desync action ---
    _opt("lua-desync", "action", "action", "lua_call",
         "Вызвать Lua-инстанс: <function>[:param1=val1[:param2=val2...]] при выполнении внутрипрофильных фильтров.",
         repeatable=1),
]

assert len(NFQWS2_OPTIONS) == 64, len(NFQWS2_OPTIONS)
assert len({o["name"] for o in NFQWS2_OPTIONS}) == 64


def seed_reference(conn: sqlite3.Connection) -> dict[str, int]:
    """Заполнить справочники значениями по умолчанию (идемпотентно)."""
    for d in VALUE_DOMAINS:
        conn.execute(
            "INSERT OR IGNORE INTO value_domains(id, title, description) VALUES (?, ?, ?)",
            (d["id"], d["title"], d["description"]),
        )
    for domain, value, label, desc, order in VALUE_DOMAIN_ITEMS:
        conn.execute(
            "INSERT OR IGNORE INTO value_domain_items(domain_id, value, label, description, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (domain, value, label, desc, order),
        )
    for o in NFQWS2_OPTIONS:
        conn.execute(
            """
            INSERT OR IGNORE INTO nfqws2_options(
                name, group_name, scope, value_kind, value_domain_id,
                default_value, repeatable, is_structural, description, notes, source_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                o["name"], o["group_name"], o["scope"], o["value_kind"],
                o["value_domain_id"], o["default_value"], o["repeatable"],
                o["is_structural"], o["description"], o["notes"],
                o["source_version"],
            ),
        )
    for w in WINWS2_SOURCE_OPTIONS:
        conn.execute(
            """
            INSERT OR IGNORE INTO winws2_source_options(
                name, action, maps_to_option_id, description, notes, source_version
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                w["name"], w["action"], w["maps_to_option_id"],
                w["description"], w["notes"], w["source_version"],
            ),
        )
    return {
        "value_domains": conn.execute("SELECT COUNT(*) FROM value_domains").fetchone()[0],
        "value_domain_items": conn.execute("SELECT COUNT(*) FROM value_domain_items").fetchone()[0],
        "nfqws2_options": conn.execute("SELECT COUNT(*) FROM nfqws2_options").fetchone()[0],
        "winws2_source_options": conn.execute("SELECT COUNT(*) FROM winws2_source_options").fetchone()[0],
    }
