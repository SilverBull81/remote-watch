# Развёртывание gateway

Version 1.1.4

Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6

Дата и время последнего изменения: 261222-131016

## Когда он нужен

Gateway централизует доступ к провайдерам и авторизацию нескольких приложений.
Один сервер обслуживает много Identity, чатов и ntfy topics. Четыре приложения
не требуют четырёх серверов: настройте учётные записи и получателей для каждого приложения.
Уведомления и команды имеют независимые токены, права, процессы и журналы.
При прямой отправке уведомлений сервер не нужен; для приёма встроенных команд нужен
command gateway. Термина relay в текущем API больше нет.

```text
Application -- notifications HTTPS --> notification gateway --> Telegram / ntfy
Application <-- commands HTTPS ------> command gateway <-----> messenger
                          Caddy: общий внешний HTTPS endpoint
```

Manager `gateway_server` запускает собственные дочерние процессы, принимает их
heartbeat, делает ограниченные восстановления и общую остановку. Внешний Caddy
при external остаётся отдельным процессом/службой. Не запускайте параллельно
отдельный reader или второй manager над теми же SQLite/bot token.

## Создание комплекта

Установите в venv `remote-watch[gateway,commands,telegram,ntfy]` из проверенного
репозитория/артефакта. Для Windows-службы добавьте `service`, для UI — `tray`.
Укажите **Python этого venv**, который должен запускать сервер:

```console
python -m remote_watch.gateway_server.deploy --directory ./gateway --endpoint https://gateway.example.test:8443 --python /absolute/path/to/venv/bin/python --dry-run
```

На Windows `--python` выглядит как `C:\Apps\RemoteWatch\.venv\Scripts\python.exe`.
Находясь в нужном venv, можно не задавать --python: используется текущий интерпретатор.
Проверьте план и повторите без --dry-run. Выберите `--components notifications`,
`commands` или `both` (default). Deploy не устанавливает пакеты/службы, не открывает
SQLite, не разрешает environment credentials и не запускает процессы.

В комплекте: общий JSON, конфиги компонентов, клиентские примеры, стандартный ICO
в logo/, start/status/stop/check/doctor launchers, Windows service
launchers и инструкции, Linux unit/scripts. В новые JSON прописан путь к ICO.

Рабочие конфиги находятся в `config/`, примеры — в `config/examples/`:

```text
gateway/
  config/
    gateway_server.local.json
    notification_gateway.local.json
    command_gateway.local.json
    Caddyfile                         # managed Caddy без внешнего конфига
    examples/
      gateway_server.example.json
      notification_gateway.example.json
      command_gateway.example.json
      notification_client.example.json
      command_client.example.json
      gateway_doctor.client.example.json
      Caddyfile.example
  logo/
  control/
  data/
  logs/
  START_HERE.md
  SERVICE.md
```

Control/data/logs создаются при работе, не самим deploy. Скрипты запуска остаются
в корне комплекта и выбирают `config/gateway_server.local.json` независимо от cwd.
JSON-пути считаются от папки своего файла: `../control`, `../logs/gateway_server`,
`../logo/remote_watch.ico`, а в командном JSON — `../data/commands`.
Примеры рассчитаны на **копирование в config/** с нужным рабочим именем и заполнение,
а не на непосредственный запуск из examples. Клиентские примеры переносятся на
клиентскую машину и настраиваются относительно её config/ и собственного CA.

## Подключение существующей установки

```console
python -m remote_watch.gateway_server.deploy --directory ./gateway --endpoint https://gateway.example.test:8443 --notifications-config /absolute/path/notification_gateway.local.json --commands-config /absolute/path/command_gateway.local.json --dry-run
```

Старые JSON и их относительные state/SQLite пути сохраняются. Существующие файлы
не перезаписываются, CA не создаётся заново. `--update-templates` записывает
**отдельные** версионные предложения и безопасный отчёт различий; не заменяет
рабочие настройки. Перед миграцией планово остановите прежних владельцев и сохраните
журналы. Резервную копию SQLite делайте при остановленных владельцах/по согласованной
процедуре SQLite, не случайным копированием одного файла при активном WAL.

### Переезд прежней плоской структуры

Обновление библиотеки само файлы не переносит. Старые явные пути CLI остаются
действительными; новую структуру создаёт deploy. Если он видит прежний
`gateway_server.local.json` в корне, обычный вызов, включая dry-run, завершается
`layout_migration_required` до записи файлов. Это защита от второго набора настроек.
`--update-templates` разрешён: он создаёт только предложения в `templates/<версия>/`
с новой структурой комплекта; запускать сервер прямо из этой папки нельзя.

1. Сохраните конфиги и при остановленных владельцах — журналы. Если сервер работает
   как Windows-служба, выполните stop/remove **с прежним путём конфига до переноса**.
   Завершите только пользовательский pythonw-процесс с `--tray` и прежним путём
   конфига (как описано в инструкции службы), либо полностью выйдите из сеанса Windows.
   Headless лишь скрывает иконку; простой RDP disconnect не завершает контроллер.
2. Перенесите рабочие JSON в config/. Для каждого относительного пути сначала
   определите прежний абсолютный путь, затем сохраните его новым относительным
   либо абсолютным значением. Обычно control/logs/logo/state_dir получают `../`;
   ссылки на компоненты в общем JSON остаются именами соседних файлов.
   Сохраните также прежние пути CA, дополнительных файлов и внешних executable.
3. Сравните новый комплект из templates/<версия> и вручную обновите launchers/
   systemd unit/инструкции в корне. Перенесите публичные примеры в config/examples/.
   Рабочие JSON, SQLite, Identity, tokens, owner_id и CA не заменяйте шаблонами.
4. Проверьте новый общий JSON и совпадение абсолютных state/control/log/CA путей.
   Windows-службу установите заново с новым путём: service binding хранит его точно.
   Для systemd обновите ExecStart и выполните daemon-reload по инструкции службы.
5. Запустите сервер, синхронизируйте трей и проверьте doctor, уведомления и команды.

Внешний Caddy не управляется deploy: перенос его действующего Caddyfile требует
отдельного обновления пути в его собственной службе/команде запуска. Storage CA
должен остаться прежним; смена пути JSON не должна создавать новый root CA.
Файлы, переданные через --notifications-config/--commands-config/--caddy-config,
остаются на указанных местах. Для полного переезда в config их переносит оператор.

## Настройка и первый запуск

1. Заполните `remote_recipients` и `app_clients` notification gateway.
2. Для команд задайте экземпляры в `app_clients[].instances` и права чатам
   в `remote_command_sources[].sender_access`. Общие списки прав можно вынести
   в `command_sets` и указать по имени в `command_set`.
3. Согласуйте Identity, aliases и отдельные gateway tokens с приложениями.
4. Проверьте общий JSON и отдельные компоненты через --check-config.
5. Настройте [HTTPS](TLS.md), сохраняя явное CA storage и отдельную папку логов Caddy.
6. Запустите manager, проверьте status и server/client doctor, затем реальную
   тестовую отправку и безопасную команду status.

```console
python -m remote_watch.gateway_server --config config/gateway_server.local.json --start
python -m remote_watch.gateway_server --config config/gateway_server.local.json --status
python -m remote_watch.gateway_server --config config/gateway_server.local.json --stop
```

--start работает в foreground до остановки. Для 24/7 используйте [службу](SERVICES.md).
Windows `.ps1` может блокироваться ExecutionPolicy; прямой venv Python CLI и `.cmd`
не требуют изменения общесистемной политики. Не надо отключать её ради первого старта.

При отдельном запуске без manager существуют `python -m remote_watch.gateway` и
`python -m remote_watch.gateway.commands`. Параметры `--host 127.0.0.1 --port 8765`
или 8766 и `--allow-loopback-http` разрешают HTTP только для локального reverse proxy.
Это низкоуровневый режим с самостоятельным надзором, не дополнительный процесс
рядом с уже управляющим тем же компонентом manager.

## External и managed Caddy

External (default) подходит для уже работающей Caddy-службы. Manager её не запускает,
не перезапускает, не останавливает и не проверяет публичный ingress. Не заменяйте
рабочий Caddyfile сгенерированным примером без осмотра маршрутов и storage.

Managed требует явных executable/config/data_dir и соответствующих deploy-параметров.
Manager проверяет filesystem storage, запускает собственный snapshot config и
наблюдает локальный admin API. Это не проверка доступности с клиентской машины.
У одного Caddy-процесса один владелец; нельзя одновременно управлять им через SCM
и через managed child. Смена аккаунта/пути не должна создавать новый root CA.

## Оповещения владельцу

Получатели задаются в `config/gateway_server.local.json` в
`application.alerts.remote_recipients`. Пустой список `[]` отключает оповещения.
`grace_period` и `cooldown` находятся рядом с этим полем.

Если чат уже описан в notification gateway, перечислите имена из
`remote_recipients[].name` файла, указанного в `notifications.config`:

```json
{
  "application": {
    "alerts": {
      "cooldown": 60,
      "grace_period": 180,
      "remote_recipients": {
        "from_notification_gateway": ["app1-telegram"],
        "display_mode": "text"
      }
    }
  }
}
```

Выбирайте только тех получателей, которым нужны служебные сообщения. При
отсутствии `display_mode` Gateway использует оформление каждого получателя.

Для отдельного получателя укажите полный список в том же поле. Этот вариант
работает и в установке без компонента notifications:

```json
{
  "application": {
    "alerts": {
      "remote_recipients": [
        {
          "name": "operator",
          "provider": "telegram",
          "settings": {
            "telegram_token_env": "RW_OPERATOR_TELEGRAM_TOKEN",
            "chat_id": 123456789,
            "display_mode": "text"
          }
        }
      ]
    }
  }
}
```

Для Telegram используйте `telegram_token` или `telegram_token_env`, для ntfy —
`ntfy_token` или `ntfy_token_env` и `topic`. В обоих вариантах Gateway создаёт
отдельные прямые каналы. Отправка не зависит от listener уведомлений. Предел —
восемь получателей, по 16 ожидающих сообщений и одна попытка на сообщение.
Cooldown объединяет близкие переходы одного компонента.

Сообщения на английском идут при замеченных manager failed/degraded/restarting
и последующем ready. При плановой остановке из трея, CLI, службы или по Ctrl+C
один раз ставится в очередь `Gateway server is stopping (planned shutdown).`
Это сообщение не ждёт cooldown/grace_period и отправляется до закрытия компонентов;
закрытие служебного runtime даёт ограниченное время на обработку очереди (2 секунды).
Сообщение означает начало остановки, не подтверждает, что она успешно закончилась.
Ошибка отправки не отменяет очистку ресурсов. При недоступном Интернете, аварийном
завершении или отключении питания доставка не гарантируется. Откат после ошибки
запуска не выдаётся за плановую остановку.

После успешного запуска всем настроенным получателям один раз ставится в очередь
`Gateway server has started.` Если Gateway начал обслуживать запросы в состоянии
`degraded`, сообщение содержит это состояние. Выдержки cooldown и grace_period
на сообщение о запуске не влияют. Перезапуск дочернего компонента отражается
своими оповещениями об отказе и восстановлении.
External Caddy, недоступность всей VM, смерть самого manager и ошибки бизнес-логики
приложения автоматически этим механизмом не покрываются. Для них нужен внешний
наблюдатель. `alerts=enabled` не подтверждает доставку; смотрите `alert_delivery`.

## Что сохранять

Сохраняйте общий/связанные JSON, постоянные client/hub/source SQLite, owner_id,
Identity, bot-reader cursors, CA storage и доверенный root на клиентах.
Обычное обновление не требует их удаления. Manager закрывает только собственные
процессы; PID из старого status не используется для убийства чужого процесса.
UNKNOWN не исчезает от restart и не разрешает повтор callback.
