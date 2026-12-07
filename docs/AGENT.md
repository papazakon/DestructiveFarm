# Работа агента с фермой

Потребуются адрес `FARM_URL`, API-токен `FARM_TOKEN` и эта репа. Машиночитаемые возможности и развернутая ревизия доступны через `/api/v1/capabilities`. HTTP-контракты описаны в [API.md](API.md), формат Python-скрипта в [README](../README.md).

Готовый клиент [tools/farmctl.py](../tools/farmctl.py) использует только стандартную библиотеку Python 3.

```bash
export FARM_URL=http://SERVER_IP:48763
export FARM_TOKEN=TOKEN_FROM_SERVER
python3 tools/farmctl.py get capabilities
python3 tools/farmctl.py get services
python3 tools/farmctl.py validate examples/demo_script.py
python3 tools/farmctl.py upload examples/demo_script.py --service 1 --name demo_get.py --start
python3 tools/farmctl.py runs --script 1 --only-flags
python3 tools/farmctl.py get scripts/1
python3 tools/farmctl.py get runs/1
python3 tools/farmctl.py stats --window 300
python3 tools/farmctl.py stop 1
python3 tools/farmctl.py start 1
python3 tools/farmctl.py backup farm-backup.sqlite
```

Используй id из ответа upload. Для работы со всеми маршрутами есть `get`, `post`, `put`, тело JSON читается из файла.

```bash
python3 tools/farmctl.py post services --json service.json
python3 tools/farmctl.py put scripts/1 --json script.json
python3 tools/farmctl.py put settings --json jury.json
python3 tools/farmctl.py post flags --json flags.json
```

При правке скрипта сначала останови его, дождись running=false, прочитай код через scripts/ID, отправь PUT и включи start. Код в работающем процессе является снимком на начало обхода. Успешная загрузка подтверждает сохранение, работу проверяй через runs и вердикты флагов. При ERROR читай output в runs/ID, там исходный traceback. validate проверяет синтаксис и предупреждает об аргументах, корректность прикладной логики проверяется выполнением.

Скрипт получает позиционные host и port, регулярку через FARM_FLAG_REGEX. Он печатает результаты в stdout. Накопительный accepted является числом подтвержденных уникальных флагов первого источника. Повторы и число попыток доступны отдельно. Токен фермы и учетные данные хранятся вне репозитория.

Долгий GET на 70 с требует timeout фермы больше 70 и собственного сетевого timeout больше 70. При period=30 и max_instances=2 второй обход начнется до завершения первого. Проверяй running_instances и long_running через scripts/ID. max_instances=1 отключает перекрытие. Пределы опубликованы в capabilities. Архивируй старые тестовые группы PUT services/ID с archived=true и остальными полями сервиса, сохраняя историю. Для обычной работы выбирай сервисы с archived=false.

Демонстрационные проверки выполняются GET-скриптом examples/demo_script.py на локальных HTTP-сервисах VPS. Вспомогательные сервисы и имитатор жюри являются отдельным контейнером и остаются работать для ручной проверки пользователя.

Для своей команды прочитай сервис, задай own_target и отправь PUT с остальными полями. Собственные находки читай `get 'own-findings?window=300'`. Они содержат service_name, script_name, target, flag, created и run_id. Фильтры service_id и script_id позволяют найти, какие проверки получают свой флаг. Эти находки исключены из жюри и общих счетчиков сдачи, в /stats есть own_services и own_scripts. Для внешних флагов обязательно указывай точный адрес target, чтобы исключение своей цели применилось.
