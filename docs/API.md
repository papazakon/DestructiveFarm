# HTTP API для Codex

Базовый адрес `http://HOST:PORT`. Все запросы, кроме `/healthz`, требуют `X-Token: TOKEN` или `Authorization: Bearer TOKEN`. Альтернатива - HTTP Basic с произвольным логином и `FARM_PASSWORD`. Токен берется из `/opt/destructive-farm/farm.env`. Не включай пароли, API-токены и рабочие флаги в GitHub-коммиты.

Ответы JSON, ошибки имеют вид `{"error":"description"}`. Коды 400 означают неверный запрос, 401 отсутствие авторизации, 404 отсутствие записи, 409 попытку редактирования работающего скрипта. Загрузка ограничена 1 MiB, код скрипта 250000 символами. Даты представлены Unix timestamp в секундах. Идентификаторы числовые.

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/healthz` | 200 при рабочем heartbeat, иначе 503 |
| GET / POST | `/api/v1/services` | Список / создание групп |
| PUT | `/api/v1/services/{id}` | Полная замена настроек группы |
| GET / POST | `/api/v1/scripts` | Список с кодом / загрузка скрипта |
| PUT | `/api/v1/scripts/{id}` | Замена кода и настроек остановленного скрипта |
| POST | `/api/v1/scripts/{id}/start` | Включить расписание, следующий запуск сразу |
| POST | `/api/v1/scripts/{id}/stop` | Выключить расписание и остановить процессы |
| GET | `/api/v1/runs` | История с пагинацией |
| GET | `/api/v1/runs/{id}` | Вывод, флаги и статусы одного запуска |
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

Вместо multipart можно передать JSON с `service_id`, `name`, `code` и необязательными `flag_regex`, `period`, `timeout`. Null или пустая строка у переопределений означает наследование. Скрипт создается остановленным. Для правки сначала `/stop`, затем дождись `running=false` в списке скриптов, отправь PUT и включи `/start`.

## История

`/runs` принимает `service_id`, `script_id`, `only_flags=1`, `since=TIMESTAMP`, `limit` от 1 до 200 и `offset`. Возвращает `items` и `total`. Один run соответствует одной цели. `found` считает уникальные флаги в этом запуске, `fresh` первые находки во всей базе. Разность отражает локальные дубли. Статусы `RUNNING`, `OK`, `STOPPED`, `ERROR`, `TIMEOUT`, `OUTPUT_LIMIT`, `REGEX_ERROR`, `INTERRUPTED`.

`/flags` принимает `status`, `service_id`, `script_name`, `target`, `q`, `limit`, `offset`. `q` ищет подстроку в флаге и ответе жюри. `script_name` и `target` соответствуют первой находке. Последующие источники доступны через `/flag`. Значения query string должны быть URL-encoded.

`/stats?window=300` возвращает `groups` по паре script_id/service_id. Поля `found`, `fresh`, `duplicates` относятся к находкам за окно, `accepted` считает находки с текущим ACCEPTED, включая повторы. `queue` содержит общие количества флагов по статусам, `events` последние ошибки фоновых задач, `heartbeat` время последнего цикла планировщика.

## Прием готовых флагов

```json
[{"flag":"DEMO_0123456789abcdef01234567", "sploit":"my-script", "team":"10.10.1.1:8080", "service_id":1}]
```

POST `/api/v1/flags` или `/api/post_flags` принимает массив. Поля `sploit`, `team`, `service_id` необязательны. Флаги уже выделены клиентом, повторная проверка регуляркой не выполняется. Ответ содержит `found`, `fresh`, `duplicates`. Повторный POST сохраняет повторное обнаружение, очередь остается уникальной по строке флага. Партия сохраняется по элементам. При ошибке в середине часть данных могла сохраниться, повтор безопасен для очереди и добавит записи о повторных обнаружениях.

## Сдача жюри

PUT `/api/v1/settings` заменяет всю конфигурацию. GET возвращает ее, включая приватные параметры адаптера.

```json
{
  "protocol":"ructf_http",
  "config":{"SYSTEM_URL":"http://jury/flags", "SYSTEM_TOKEN":"TEAM_TOKEN"},
  "custom_code":"",
  "submit_period":5,
  "submit_limit":50,
  "flag_lifetime":300
}
```

Протоколы `disabled`, `ructf_tcp`, `ructf_http`, `forcad_tcp`, `volgactf`, `custom`. Для `custom` передай код `submit_flags(flags, config)` в `custom_code`, контракт в README. Текущая отправка заканчивается с предыдущим snapshot настроек, следующая использует новый. Таймаут адаптера 20 секунд, исключения сохраняются в истории и оставляют флаги в очереди.
