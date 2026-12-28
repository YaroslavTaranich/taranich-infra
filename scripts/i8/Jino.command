#!/bin/sh
cd "$(dirname "$0")" || exit 1
ulimit -c 0
/usr/bin/python3 -I -B access_mac.py && echo 'Готово. Обе проверки прошли.' || echo 'Есть ошибки. Сообщите только статус без секретов.'
printf 'Enter для выхода '
read -r done
