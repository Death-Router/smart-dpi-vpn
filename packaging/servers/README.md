# Пул VPN-серверов Amnezia Premium
#
# Кладите сюда awg-конфиги (.conf) по одному файлу на страну:
#   gl.conf, ee.conf, md.conf, ...
# Имя файла (без .conf) = код страны для awg-select.sh.
#
# Конфиг должен содержать [Interface]/[Peer] + параметры AmneziaWG
# (Jc/Jmin/Jmax, S1-S4, H1-H4, HeaderProtectionKey, I1, ...).
# Строку DNS= установщик убирает сам; Table=off/MTU/PostUp допишет.
#
# ГДЕ ВЗЯТЬ: Amnezia-приложение → сервер Amnezia Premium → страна →
# протокол AmneziaWG → экспорт/backup. Файл .backup — это JSON:
# интересует containers[amnezia-awg].awg.last_config -> "config".
#
# Секреты: файлы содержат приватные ключи. Не публикуйте каталог.

## Проверка серверов

`awg-select.sh pool` — таблица состояния пула (активен/ok/fail).
Сервер, упавший дважды, пропускается ротацией на час; активный сервер
получает ok автоматически при успешной проверке туннеля.