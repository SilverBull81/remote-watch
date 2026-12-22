# Настройки и идентификаторы

Version 1.2.0

Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6

Дата и время последнего изменения: 261127-104936
## Какие файлы нужны

| Файл | Кто читает | Для чего |
| --- | --- | --- |
| Настройки приложения в Python | Приложение | WatcherConfig, provider factories, logging |
| `command_client.local.json` | `load_command_client` | HTTPS/Identity/token/SQLite командного клиента |
| `notification_gateway.local.json` | Notification gateway | Получатели и права приложений |
| `command_gateway.local.json` | Command gateway | Клиенты, экземпляры, источники и права отправителей |
| `gateway_server.local.json` | Manager/deploy/service | Пути компонентов, управление процессами, UI, оповещения владельцу |
| `gateway_doctor.client.local.json` | Client doctor | Проверка внешнего маршрута и собственных прав приложения |

Публичные [примеры](examples/) — шаблоны, не рабочие credentials.
Общего JSON-загрузчика WatcherConfig нет. `notification_client.example.json` из
deploy — памятка для создания `NotificationGatewayClientConfig` в приложении,
а не отдельная команда загрузки. Command client JSON имеет настоящий загрузчик.

## Версия схемы и токены

Все новые JSON-файлы Gateway, командного клиента и client doctor используют
`"schema_version": 2`. Версия задаётся в каждом файле отдельно. Remote Watch 1.5
также читает схему 1, поэтому сервер, компоненты и клиентов можно обновлять
по отдельности. Смешивать поля двух схем в одном файле нельзя.

| Поля схемы 2 | Где указать | Кто выдаёт |
| --- | --- | --- |
| `gateway_token` / `gateway_token_env` | `app_clients[]` и соответствующие настройки клиента | Оператор генерирует случайный секрет |
| `telegram_token` / `telegram_token_env` | `settings` получателя уведомлений или Telegram-источника команд | BotFather |
| `ntfy_token` / `ntfy_token_env` | `settings` получателя уведомлений или ntfy-источника команд | Сервер ntfy |

Поле без суффикса хранит сам секрет, `_env` — имя переменной окружения. Укажите
один вариант. Gateway-секреты содержат 32–512 символов из `[A-Za-z0-9_-]`.
Для уведомлений и команд создайте отдельные секреты. Для разных `app_clients`
одного канала используйте разные значения. У клиентов Gateway хранятся только
их собственные gateway-секреты. Служба Windows читает окружение своего аккаунта.

## Notification gateway JSON

- `remote_recipients[]` задаёт `name`, `provider` и `settings`. Имя обозначает
  настройку отправки в конкретный Telegram-чат или ntfy-топик.
- `app_clients[]` задаёт имя клиента, `gateway_token` или `gateway_token_env`, точную
  `identity` и список `allowed_remote_recipients`. В нём перечисляются значения
  `remote_recipients[].name`, в которые клиенту разрешена отправка.

В Python имя получателя передаётся в `NotificationGatewayClientConfig(alias=...)`,
а gateway-секрет — в `token` или `token_env`. Локальный `destination_id` в
`WatcherConfig` используется для правил логирования внутри приложения.
[Пример с токенами в JSON](examples/notification_gateway.inline.example.json).

## Command gateway JSON

| Поле | Что задаёт |
| --- | --- |
| `state_dir` | Постоянная отдельная папка SQLite |
| `app_clients[]` | Имя учётной записи, gateway-секрет, `instances` и верхняя граница разрешённых действий |
| `app_clients[].instances` | Словарь «адрес в /rw → полная Identity» |
| `remote_command_sources[]` | Один Telegram-бот или ntfy-топик на запись. Поля `source_name`, `provider`, `settings`, `sender_access` и необязательный `display_mode` |
| `remote_command_sources[].sender_access[]` | Отправитель, чат или топик, `app_client_instances` и разрешённые действия |

Полная Identity состоит из `service`, `environment`, `region`, `host` и
`instance_id`. Она должна совпасть с Identity клиента. Имена в `instances` уникальны
во всём файле. Например, `/rw loadbot-one status` обращается к ключу `loadbot-one`.
У одной учётной записи может быть несколько экземпляров с общим токеном и набором
прав. Для независимых токенов заведите две записи `app_clients`.

В Telegram `sender_access` задаёт `user_id` и `chat_id` строками с числовыми ID.
В ntfy используются `actor_id` и `conversation_id`: первое совпадает с заданной
меткой читателя, второе — с закрытым командным топиком в `settings.topic`.
В обоих случаях `app_client_instances` перечисляет ключи `instances`.
Сохраняйте значение `source_name` при переименовании полей: по нему Gateway
привязывает курсор провайдера и файл журнала.

Действие должно быть разрешено и в `app_clients`, и в `sender_access`. Примеры:
[Telegram](examples/command_gateway.telegram.example.json) и
[закрытый ntfy](examples/command_gateway.ntfy.example.json).

### Именованные наборы прав

`command_sets` — необязательный словарь списков прав, например:

```json
{
  "command_sets": {
    "control": ["command:status", "command:suspend_load", "command:resume_load"],
    "observe": ["command:status"]
  }
}
```

В каждой записи `app_clients` и `sender_access` укажите **ровно одно** поле:
`"command_set": "control"` со ссылкой на набор или `"scopes": ["command:status"]`
со списком прав. Если клиенту разрешён `control`, а отправителю — `observe`,
отправитель сможет вызвать только `status`. В списках допустимы и собственные
права приложения, которые используются в `CommandSpec.required_scope`.

До 64 наборов с именами вида `[a-z][a-z0-9_-]{0,63}`. В каждом списке до 128
элементов и до 64 различных непустых прав, каждое длиной до 128 байт UTF-8.
Проверяются и неиспользуемые определения. Ссылка разворачивается в обычный
набор при чтении JSON. Имена наборов в протокол и SQLite не передаются.

### Источники времени командного gateway

Начиная с 1.4.0, необязательный раздел `trusted_time` размещается на верхнем уровне
командного JSON, на который ссылается `commands.config` из общего конфига Gateway Server.

```json
"trusted_time": {
  "sources": [
    {"provider": "utctime", "accuracy": 1.0, "timeout": 2.0},
    {"provider": "timeapi", "accuracy": 1.0, "timeout": 2.0}
  ]
}
```

Это также defaults при отсутствии раздела в старом JSON. При обновлении пакет начнёт
обращаться к `utctime.app` в дополнение к `timeapi.io`; учтите исходящие сетевые правила.
Явный список полностью заменяет defaults. Допустимо 1–4 источника; пустой список,
повторы и неизвестные поля запрещены. Для единственного источника укажите одну запись.
В `hub` можно задать `refresh_interval` (default 60 секунд) и `time_retry_interval`
(5–120 секунд, default 15). Пауза после ошибок удваивается до обычного периода.

`timeout` — весь запрос, 0.1–3 секунды. `accuracy` — явное допущение о максимальной
ошибке серверных часов, 0–2 секунды, а не гарантированная провайдером точность.
Сетевая задержка и разрешение ответа добавляются отдельно. Общий предел погрешности
остаётся 5 секунд, поэтому не всякий HTTP 200 означает пригодное показание.

Необязательный `endpoint` заменяет HTTPS URL выбранного формата. Допускается также
`provider: "https_date"`, но только с явно указанными `endpoint` и `accuracy`:
оператор сам выбирает доверенный origin и обосновывает точность его HTTP Date.
Произвольный ответ посредника, редирект или кешированный ответ не принимаются.
Credentials, query и fragment в адресе запрещены. TLS и проверка имени обязательны.

[UTCTime](https://utctime.app/api) публикует лимит 5000 запросов в сутки на IP без ключа;
один gateway при обычном периоде использует около 1440 на каждый источник в сутки.
Несколько gateway за общим IP суммируют нагрузку. Это внешний сервис без нашей гарантии
доступности. [TimeAPI](https://timeapi.io/swagger/index.html) использует другой JSON-формат.

В status/doctor и журналах `components.commands.time_health` содержит номер выбранного
источника и причины отказов остальных: timeout, dns, connect, tls_certificate, tls,
http_status, invalid_response, uncertainty. Числовые HTTP/verify коды, время запроса и
погрешность доступны без URL и текста исключений. `source_conflict` запрещает выбор
при несовместимых пригодных показаниях; ручного обхода этой проверки нет.
Отказ резервного источника при пригодном основном сам по себе не означает degraded.

## Командный клиент и client doctor

`command_client.local.json` задаёт `schema_version`, `identity`, `endpoint`,
`state_file`, `owner_id`, `gateway_token` или `gateway_token_env`. Дополнительно
можно задать `ca_file` и `display_mode`. `endpoint` — внешний HTTPS origin,
например `https://gateway.example.test:8443`. `display_mode=null` сохраняет
настройку источника. При обновлении сохраните `owner_id` и путь `state_file`.

Client doctor читает [отдельный JSON](examples/gateway_doctor.client.example.json).
В `notifications` укажите gateway-секрет и список имён `remote_recipients` для
проверки. В `commands` укажите командный gateway-секрет и проверяемые `scopes`.

## Gateway server JSON

В новом комплекте это `config/gateway_server.local.json`. Рабочие конфиги
компонентов лежат рядом, образцы — в `config/examples/`. Скрипты запуска находятся
в корне приложения. Пример для такого расположения:

```json
{
  "schema_version": 2,
  "endpoint": "https://gateway.example.test:8443",
  "control_dir": "../control",
  "log_dir": "../logs/gateway_server",
  "notifications": {"config": "notification_gateway.local.json", "host": "127.0.0.1", "port": 8765},
  "commands": {"config": "command_gateway.local.json", "host": "127.0.0.1", "port": 8766},
  "caddy": {"mode": "external"},
  "application": {"ui": "headless", "icon_path": "../logo/remote_watch.ico"}
}
```

Удалите notifications или commands, если компонент не нужен. Хотя бы один нужен.
Относительные пути считаются от **файла, в котором записаны**, не от cwd. Ссылка
manager на старый JSON не меняет базу относительных state_dir внутри старого JSON.

control_dir, log_dir и command state_dir должны быть раздельными. Manager назначает
своим control/log каталогам приватные права: не используйте общую папку Caddy или
приложения. Новые шаблоны задают `logs/gateway_server`; для Caddy выберите `logs/caddy`.
При чужих файлах обычный запуск завершается `log_directory_shared` до изменения ACL.

Необязательные `lifecycle`: startup_timeout=60, shutdown_timeout=30, kill_timeout=5,
heartbeat_interval=1, heartbeat_timeout=15. `restart`: max_restarts=3, window=300,
initial_delay=2, max_delay=30. Все времена — секунды. Повторы конечны; ошибки
конфигурации/прав/владения не исправляются бесконечными перезапусками.

`application`: ui=headless/tray, icon_path (относительно общего JSON),
log_max_bytes=1048576, log_backups=5. В `application.alerts` задаются
`cooldown`, `grace_period` и `remote_recipients`. Для служебных оповещений
можно заполнить список получателей на месте или явно перечислить имена из
`notifications.config` в `from_notification_gateway`. Пустой список отключает
служебные сообщения. Оба примера приведены в [Gateway](GATEWAY.md#оповещения-владельцу).
`grace_period` — выдержка перед оповещением о временном отказе источника команд
или доверенного времени: 0–3600 секунд, по умолчанию 0 (прежнее поведение).
Для подавления коротких эпизодов рекомендуется 180 секунд. В новых deploy-шаблонах
это значение уже задано. `cooldown` ограничивает частоту отправки, а не задерживает
первое сообщение. Восстановление сообщается только после оповещения об отказе.
Сообщение о плановой остановке не ждёт ни cooldown, ни grace_period.

Журнал manager создаётся при первой записи за день:
`log_dir/YYYY/MM. Month/gateway_server_log_YYMMDD.jsonl`, по местному времени ОС.
Дни без записей пропускаются. `log_max_bytes` и `log_backups` ограничивают размер
и число архивов **внутри каждого дня**, не количество хранимых дней. Старые плоские
`gateway_server.jsonl` и его архивы сохраняются; новые записи идут в календарные файлы.
Служебные сообщения владельцу: [GATEWAY.md](GATEWAY.md).

## Переход со схемы 1 на 2

Сделайте резервную копию конфигов. Обновите пакет перед переключением схемы.
Прежние файлы со схемой 1 продолжают работать до планового обновления.

1. В notification gateway перенесите `destinations` в `remote_recipients`,
   замените `alias` на `name`, а `principals` и `aliases` — на `app_clients`
   и `allowed_remote_recipients`. Сохраните значения имён и токенов.
2. В command gateway перенесите значения `targets` в `instances` соответствующих
   записей `app_clients`. Перенесите `sources` в `remote_command_sources`,
   `source_id` в `source_name` и `access` в `sender_access`. В каждом правиле
   переименуйте `targets` в `app_client_instances`. Для Telegram замените
   `actor_id` и `conversation_id` на `user_id` и `chat_id`. Если использовались
   именованные права, перенесите `scope_sets` и `scope_set` в `command_sets`
   и `command_set`.
3. В общем JSON перенесите `application.alerts.destinations` в
   `application.alerts.remote_recipients`. Для полной записи замените `alias`
   на `name`, для ссылки выберите явные имена из notification gateway.
4. Переименуйте поля токенов по таблице выше. В обновляемых файлах укажите
   `"schema_version": 2`. В client doctor поле `notifications.aliases`
   переименуйте в `notifications.remote_recipients`. Python-настройки адаптеров
   используют прежние аргументы.
5. Проверьте JSON через `--check-config` и выполните плановый перезапуск
   затронутых процессов. Сохраните Identity, адреса экземпляров, значения имён
   источников, `owner_id`, абсолютные пути SQLite и CA. Deploy сохраняет
   существующие рабочие файлы.

## Проверка

```console
python -m remote_watch.gateway_server --config config/gateway_server.local.json --check-config
python -m remote_watch.gateway --config config/notification_gateway.local.json --check-config
python -m remote_watch.gateway.commands --config config/command_gateway.local.json --check-config
```

При ошибке общий и командный CLI указывают причину, поле и, где возможно, строку и
столбец. `component_field` относится к связанному JSON, выбранному настройкой
`commands.config` или `notifications.config`. Для независимых ошибок разных источников
времени проверка выводит несколько подсказок за один проход. Если поле отсутствует,
координаты указывают на содержащий его объект. Значения и неизвестные имена полей скрыты.

Модуль `remote_watch.gateway` проверяет конфиг уведомлений. Если ему передать
командный JSON, `command_config_given` подскажет использовать `remote_watch.gateway.commands`.

Это проверка структуры и ссылок без запуска, SQLite recovery или отправок провайдеру.
Она не доказывает валидность provider token, доступность HTTPS и готовность приложения.
Неизвестные/повторные ключи и неверные типы JSON отвергаются. Ошибка содержит
фиксированный code/field и безопасную подсказку, а не введённые секреты.
