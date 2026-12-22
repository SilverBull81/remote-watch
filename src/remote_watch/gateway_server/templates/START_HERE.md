# Gateway server: первый запуск

Version 1.1.5

Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6

Дата и время последнего изменения: 261222-131016

Комплект создан remote-watch **@@VERSION@@**. Он не устанавливает зависимости,
не запускает процессы, не регистрирует службы и не читает environment credentials.

Рабочие настройки: config/gateway_server.local.json, config/notification_gateway.local.json,
config/command_gateway.local.json; для нового managed Caddy — config/Caddyfile.
Образцы серверных и клиентских JSON и Caddyfile находятся в config/examples/.
Примеры сначала копируют в config с рабочим именем и заполняют: их относительные
пути рассчитаны на config, а не на прямой запуск из examples. Скрипты остаются в корне.
Данные, control, logs, logo и CA находятся вне config; JSON ссылаются на них через ../.

## Настройка

1. Используйте установленный venv с gateway,commands и нужными provider extras.
   Для Windows-службы добавьте service, для иконки — tray.
2. В config/gateway_server.local.json проверьте внешний HTTPS endpoint и внутренние
   loopback-порты. Выделите manager log_dir=../logs/gateway_server, не общую logs.
   Внутри появятся год/месяц и непустые ежедневные JSONL; Caddy пишет отдельно.
   application.alerts.grace_period=180 скрывает краткие сбои источников команд
   и времени только в сообщениях владельцу; health и журналы меняются сразу.
   application/alerts — вложенные объекты в этом JSON, не отдельные файлы.
   Служебные получатели задаются в application.alerts.remote_recipients; [] отключает их.
   Укажите полный список либо объект {"from_notification_gateway": ["app1-telegram"]}
   с именами из notification gateway. У объекта можно задать display_mode: "text".
   Успешный запуск и плановая остановка ставят отдельные сообщения без выдержки cooldown/grace_period.
3. Заполните config/notification_gateway.local.json: remote_recipients и app_clients.
   В allowed_remote_recipients перечислите имена нужных получателей.
4. Заполните config/command_gateway.local.json: в app_clients задайте instances
   и токены приложений, в remote_command_sources — ботов или закрытые топики.
   В sender_access Telegram укажите user_id, chat_id и app_client_instances.
   Имена экземпляров используются в /rw <имя> status. Один бот может читать
   команды для нескольких экземпляров. Выберите command_set из command_sets
   или укажите список scopes отдельно у клиента и отправителя.
   trusted_time.sources задаёт источники UTC; defaults — UTCTime и TimeAPI.
   Проверка без регистрации: python -m remote_watch.diagnostics.time_probe --config config/command_gateway.local.json.
5. gateway_token, telegram_token и ntfy_token хранят сам секрет. Вариант с
   суффиксом _env хранит имя переменной. Для уведомлений и команд нужны разные
   случайные gateway-секреты минимум по 32 символа.
6. В приложении используйте соответствующие config/examples/*client* примеры.
   command_client читает load_command_client. notification_client — памятка:
   remote_recipient передаётся в alias, gateway_token — в token при создании
   NotificationGatewayClientConfig. Client endpoint — внешний HTTPS origin.
7. Настройте Caddy и доверие root CA. Для существующей Caddy-службы оставьте external;
   config/examples/Caddyfile.example не заменяет рабочий Caddyfile автоматически. Для Caddy нужен
   доступ аккаунта к storage и папке журнала. Образец пишет logs/caddy-runtime.log.
8. Удалите неиспользуемый компонент из общего JSON. Неиспользуемые получатели
   удаляются также из списков allowed_remote_recipients и from_notification_gateway. Публичный ntfy не допускается для команд.

## Переезд старой установки

Deploy отказывается создавать новый рабочий набор, если в корне найден прежний
gateway_server.local.json: code=layout_migration_required. Для просмотра нового
комплекта используйте --update-templates; он появится в templates/версия и не заменит
рабочие файлы. Не запускайте сервер из папки предложений.

Перед переносом остановите прежних владельцев и сохраните конфиги/журналы.
Windows-службу сначала stop/remove со старым путём; завершите только прежний
пользовательский pythonw-процесс с --tray и точным старым путём конфига, как описано
в SERVICE.md. Альтернатива — полный выход из сеанса Windows. Headless только скрывает
иконку, RDP disconnect оставляет контроллер работающим.
Перенесите рабочие JSON в config и сохраните **те же абсолютные пути** к SQLite,
control, логотипу, журналам и CA: относительные значения обычно получают ../.
Не заменяйте рабочие tokens/Identity/owner_id и SQLite публичными шаблонами.
Вручную обновите корневые скрипты/unit из нового комплекта, выполните check-config,
заново install/start Windows-службы с новым путём и sync-tray, затем doctor и оба канала.
Внешний Caddy требует отдельного обновления пути своей службы, если перемещён его
Caddyfile; существующий storage CA должен сохраниться. Явные внешние ссылки deploy не переносит.

## Проверка и запуск

Во всех командах ниже python означает Python **выбранного venv**.

```console
python -m remote_watch.gateway_server --config config/gateway_server.local.json --check-config
python -m remote_watch.gateway_server --config config/gateway_server.local.json --start
```

Во втором окне:

```console
python -m remote_watch.gateway_server --config config/gateway_server.local.json --status
python -m remote_watch.diagnostics.gateway_doctor --mode server --config config/gateway_server.local.json --online
```

Запустите client doctor на клиентской машине с заполненным
config/examples/gateway_doctor.client.example.json, затем тестовое уведомление и status-команду.
Server doctor проверяет внутренние listeners, не внешний Caddy/TLS.

Если PowerShell запрещает .ps1, используйте прямые Python-команды или service .cmd.
Не меняйте общесистемную ExecutionPolicy. Caddy reload работает только при уже
запущенном Caddy; для первого старта нужен run или старт его службы.

Для отдельной ошибки конфига проверьте нужный компонент:

```console
python -m remote_watch.gateway --config config/notification_gateway.local.json --check-config
python -m remote_watch.gateway.commands --config config/command_gateway.local.json --check-config
```

## Работа и обновление

Остановка: stop.ps1/.sh либо Python CLI --stop. Для 24/7 см. SERVICE.md.
При application.ui=tray меню содержит About и Stop Server. Подпись иконки —
Remote Watch Gateway. В службе это
отдельный пользовательский controller, не второй manager.
После обновления пакета выполните sync-tray.cmd. Явный перезапуск только иконки —
restart-tray.cmd; службу он не останавливает. Однократный переход со старого
контроллера 1.0.0 описан в SERVICE.md, раздел «Обновление контроллера».

Существующие JSON/SQLite/CA не заменяются deploy. Сохраняйте прежние пути и owner_id,
не запускайте одновременно старого и нового reader. Повтор deploy добавляет только
отсутствующее, --update-templates создаёт отдельные versioned proposals.
Обновления проверяйте в окне обслуживания; callbacks с UNKNOWN не повторяются.
