# HTTP API для Codex

Базовый адрес `http://HOST:PORT`. API требует `X-Token: TOKEN` или `Authorization: Bearer TOKEN`. Альтернатива - HTTP Basic с `FARM_USERNAME` и `FARM_PASSWORD`. В браузере используется форма `/login` и подписанная HttpOnly-сессия. API возвращает JSON 401 без всплывающего Basic-окна. Токен берется из `/opt/destructive-farm/farm.env`. Не включай пароли, API-токены и рабочие флаги в GitHub-коммиты.

Ответы JSON, ошибки имеют вид `{"error":"description"}`. Коды 400 означают неверный запрос, 401 отсутствие авторизации, 404 отсутствие записи, 409 попытку редактирования работающего скрипта. Загрузка ограничена 1 MiB, код скрипта 250000 символами. Даты представлены Unix timestamp в секундах. Идентификаторы числовые.

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/healthz` | 200 при рабочем heartbeat, иначе 503 |
| GET | `/api/v1/capabilities` | Версия развернутого кода, лимиты и список HTTP-инструментов |
| GET / POST | `/api/v1/services` | Список / создание групп |
| PUT | `/api/v1/services/{id}` | Полная замена настроек группы |
| GET / POST | `/api/v1/scripts` | Список с кодом / загрузка скрипта |
| GET | `/api/v1/scripts/{id}` | Код, настройки и состояние одного скрипта |
| POST | `/api/v1/scripts/validate` | Проверка поля code, синтаксис и предупреждения по контракту |
| PUT | `/api/v1/scripts/{id}` | Замена кода и настроек остановленного скрипта |
| POST | `/api/v1/scripts/{id}/start` | Включить расписание, следующий запуск сразу |
| POST | `/api/v1/scripts/{id}/stop` | Выключить расписание и остановить процессы |
| GET | `/api/v1/runs` | История с пагинацией |
| GET | `/api/v1/runs/{id}` | Вывод, флаги и статусы одного запуска |
| GET | `/api/v1/own-findings?window=300` | Свои флаги без сдачи, фильтры и группы источников |
| GET / POST | `/api/v1/flags` | Очередь и статусы / добавить флаги |
| GET | `/api/v1/flag?flag=VALUE` | Находки и попытки сдачи флага |
| GET | `/api/v1/stats?window=300` | Статистика за окно, общие счетчики очереди |
| GET / PUT | `/api/v1/settings` | Настройки сдачи и код адаптера |
| GET | `/api/v1/backup` | Согласованный SQLite snapshot |
| GET | `/api/get_config?service_id=1` | Совместимость с start_sploit.py |
| POST | `/api/post_flags` | Прием от внешних клиентов |

## Быстрая интеграция

Для задачи в Codex укажи URL фермы, местоположение API-токена и репозиторий. Прочитай этот файл, получи список групп и скриптов. После загрузки используй возвращенный `id`, включи расписание, опрашивай `/runs?script_id=ID`, затем `/runs/ID` и историю флага. Успешный POST загрузки означает сохранение кода. Работу проверяй по истории запусков и вердиктам.

```python
import os
import requests

base = os.environ['FARM_URL'].rstrip('/')
session = requests.Session()
session.headers['X-Token'] = os.environ['FARM_TOKEN']

def call(method, path, **kwargs):
    response = session.request(method, base + '/api/v1/' + path, timeout=30, **kwargs)
    response.raise_for_status()
    return response.json()

service = call('POST', 'services', json={
    'name': 'Demo',
    'targets': ['127.0.0.1:48764', '127.0.0.1:48766'],
    'flag_regex': r'DEMO_[a-f0-9]{24}',
    'period': 10,
    'timeout': 5,
})
with open('examples/demo_script.py', 'rb') as source:
    script = call('POST', 'scripts', data={'service_id': service['id'], 'name': 'demo.py'},
                  files={'file': ('demo.py', source)})
call('POST', f"scripts/{script['id']}/start")
print(call('GET', f"runs?script_id={script['id']}&only_flags=1"))
call('POST', f"scripts/{script['id']}/stop")
```

Вместо multipart можно передать JSON с `service_id`, `name`, `code` и необязательными `flag_regex`, `period`, `timeout`, `max_instances`. Null или пустая строка у переопределений означает наследование. Скрипт создается остановленным. Для правки сначала `/stop`, затем дождись `running=false` в списке скриптов, отправь PUT и включи `/start`.

`timeout` ограничивает весь процесс одной цели, максимум 300 с. Сетевой timeout задается в самом Python-коде. `max_instances` задает от 1 до 4 параллельных обходов одного скрипта, по умолчанию наследуется от сервиса, у сервиса default=2. Период отсчитывается от старта обхода. Список и детали скрипта содержат `running_instances`, `running_seconds` самого старого активного обхода и `long_running`, когда обход длится больше периода. Суммарно допускается 16 обходов, общий предел одновременно выполняющихся целей задается runner_concurrency.

Сервис принимает boolean `archived`, по умолчанию false. PUT с archived=true останавливает все скрипты сервиса, сохраняя историю. После восстановления запуск требуется включить вручную. Запуск скрипта в архиве возвращает 400. GET services возвращает и архивные сервисы, фильтруй archived для собственного интерфейса.

У сервиса есть `own_target`, одна строка host:port или пустая строка. Эта цель автоматически добавляется к обходу и исключается из очереди сдачи. При PUT без own_target прежнее значение сохраняется. Собственные находки доступны через GET `/api/v1/own-findings?window=300&service_id=1&script_id=1&limit=10&offset=0`. Поля фильтров необязательны, window от 1 до 604800 с. Ответ содержит total, unique_flags, items и groups по сервисам/скриптам. Дополнительный фильтр flag выбирает точную строку. У запуска `is_own=1`, в деталях флаги имеют status=OWN, attempts=0. В /stats списки own_services и own_scripts описывают находки за выбранный window.

POST /flags возвращает own, количество записей со своей цели, отдельно от fresh и duplicates. Такие записи хранятся в own_findings, не создавая flags или attempts. Для определения своей цели используется точное совпадение адреса с любым настроенным own_target, в том числе для клиента без service_id. Передавай service_id и настоящий target для правильной подписи источника. Строка имени команды вместо адреса не позволяет определить свою цель. Старые уже отправленные попытки не отменяются.

## История

`/runs` принимает `service_id`, `script_id`, `only_flags=1`, `since=TIMESTAMP`, `limit` от 1 до 200 и `offset`. Возвращает `items` и `total`. Один run соответствует одной цели. `found` считает уникальные флаги в этом запуске, `fresh` первые находки во всей базе. Разность отражает локальные дубли. Статусы `RUNNING`, `OK`, `STOPPED`, `ERROR`, `TIMEOUT`, `OUTPUT_LIMIT`, `REGEX_ERROR`, `INTERRUPTED`.

`/flags` принимает `status`, `service_id`, `script_name`, `target`, `q`, `limit`, `offset`. `q` ищет подстроку в флаге и ответе жюри. `script_name` и `target` соответствуют первой находке. Последующие источники доступны через `/flag`. Значения query string должны быть URL-encoded.

`/stats?window=300` возвращает `groups` по паре script_id/service_id. Поля `found`, `fresh`, `duplicates` относятся к находкам за окно, `accepted` в этом совместимом поле считает находки с текущим ACCEPTED, включая повторы. `queue` содержит количества флагов по статусам, `events` ошибки фоновых задач, `heartbeat` время последнего цикла планировщика.

Накопительные показатели находятся в `lifetime` для всей фермы, `scripts` по script_id, `services` по service_id и `external` по именам внешних источников. Поля `unique_flags` и `fresh` считают первые находки, `found` все обнаружения, `duplicates` повторные обнаружения, `submitted` уникальные флаги с записанной попыткой, `attempts` все записанные попытки, `accepted`, `rejected`, `queued`, `skipped` уникальные флаги по вердикту. Учет флага и его вердикта ведется по первому источнику. Дубли другого скрипта не создают ему повторный ACCEPTED. Поэтому суммы принятых по источникам совпадают с общим счетчиком. Перезапуск и изменение window не сбрасывают накопительные показатели.

`last_runs` содержит последние обходы скриптов с суммой found/fresh по целям. Поле id указывает запуск цели с ошибкой, если такой есть, иначе последнюю цель. Список статусов находится в statuses. Данные счетчиков читаются в одном SQLite snapshot. `generated_at` показывает его время.

`GET /scripts?include_code=0` возвращает компактный список без исходников, код отдельного скрипта читается через `/scripts/{id}`. Это используется при обновлении панели. `/flags?script_id=ID` фильтрует первые находки конкретного скрипта независимо от переименования.

## Прием готовых флагов

```json
[{"flag":"DEMO_0123456789abcdef01234567", "sploit":"my-script", "team":"10.10.1.1:8080", "service_id":1}]
```

POST `/api/v1/flags` или `/api/post_flags` принимает массив. Поля `sploit`, `team`, `service_id`, `script_id`, `target`, `team_name` необязательны. `target` содержит адрес, `team_name` имя команды, legacy-поле team используется как адрес, если target отсутствует. При script_id имя и группа берутся из записи скрипта. При service_id подпись команды автоматически берется из target_names. Вся партия сначала проверяется и затем фиксируется одной транзакцией. Ошибочная партия ничего не добавляет. Ответ содержит `found`, `fresh`, `duplicates`. Повторный POST сохраняет повторное обнаружение, очередь остается уникальной по строке флага.

Группа принимает targets как текстовые строки `Команда | host:port`, массив адресов с отдельным объектом target_names или массив объектов `{"address":"host:port","team":"Команда"}`. При GET targets всегда возвращается массивом адресов, target_names отдельным словарем. В запусках и находках возвращаются team_name, service_name и исходный target.

## Сдача жюри

PUT `/api/v1/settings` заменяет всю конфигурацию. GET возвращает ее, включая приватные параметры адаптера.

```json
{
  "protocol":"ructf_http",
  "config":{"SYSTEM_URL":"http://jury/flags", "SYSTEM_TOKEN":"TEAM_TOKEN"},
  "custom_code":"",
  "submit_period":5,
  "submit_limit":50,
  "flag_lifetime":300,
  "submission_enabled":true,
  "expire_queued":false,
  "runner_concurrency":16
}
```

Протоколы `ructf_tcp`, `ructf_http`, `forcad_tcp`, `volgactf`, `custom`. Старое значение disabled читается для совместимости. В новом UI отправка регулируется submission_enabled, ее выключение не меняет выбранный адаптер. runner_concurrency регулирует параллельность целей от 1 до 16. expire_queued=false сохраняет очередь при сбое жюри без ограничения времени. При true применяется flag_lifetime. Для `custom` передай код `submit_flags(flags, config)` в custom_code, контракт в README. Текущая отправка заканчивается с предыдущим snapshot настроек, следующая использует новый. Таймаут адаптера 20 секунд, исключения сохраняются в истории и оставляют флаги в очереди.
