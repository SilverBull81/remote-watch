# Архитектура и обязательные контракты

Version 1.1.2

Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6

Дата и время последнего изменения: 261222-131016
Это актуальная сводка решений, а не хронология этапов. Точные типы/лимиты определены
в исходниках и regression tests. Пользовательская настройка — в [руководстве](../README.md).

## Границы пакетов

| Модуль | Ответственность |
| --- | --- |
| config/events/watcher/local_logging | Типизированная конфигурация, Identity, logging/lifecycle |
| notifications | Снимок LogRecord, маршруты, очереди, retry/TTL, health и gateway wire |
| adapters | Отдельные direct providers и HTTP transport; optional dependencies |
| commands | Реестр, wire/state, время, SQLite, hub/client/dispatcher и sources |
| gateway | Notification/command server и JSON/CLI, probe protocol |
| gateway_server | Процессы, supervision, deploy/resources, service/tray |
| diagnostics | Поставляемые smoke/doctor/time/resolution утилиты |
| tests/tools | Разработка и проверки, не runtime API |

Рабочие отчёты и временные окружения лежат в `.development/`, вне src/docs;
Git и sdist их исключают. Промежуточная папка setuptools тоже находится там.
Эти файлы не являются частью конфигурации или хранилищ установленного приложения.

Core интегрируется со стандартным Logger через handler/композицию. Не требуется
подкласс Logger, замена logging или совместимость со старым сторонним bot API.
Root exports ограничены; внутренние имена не становятся стабильным публичным API
из-за отсутствия начального underscore. Конструкторы не запускают сеть/фоновые задачи.

## Notification delivery

LogRecord превращается в ограниченные независимые данные. Очереди ограничивают
события и незавершённые назначения, не только ожидающие coroutine. Capacity держится
также при in-flight/retry. Очередь одного получателя не блокирует остальные.
Runtime не вызывает собственный transport logging рекурсивно. Секреты/исключения
не передаются в provider payload или безопасные diagnostics без явной redaction.

TTL и deadlines охватывают всё ожидание, retries, wakeups и network. При shutdown
ожидание конечно; никакой durable outbox или гарантии хотя бы одной попытки нет.
Неопределённая отправка может дублироваться, повтор callback команды запрещён.
Direct/gateway выбирается **для назначения**, не страны или класса приложения.

Health — пассивное последнее наблюдение, stats — история, runtime_state — lifecycle.
Принятие очищает только текущую ошибку данного получателя. Drops не выдаются за
сетевую недоступность. Наблюдение не меняет политику delivery и не делает probes.
presentation full/compact/text убирает только отображаемые поля, не Identity/IDs/ACL.

Notification gateway использует POST /v1/notifications; envelope schemas 1/2/3
остаются различимыми. Явный client display override передаётся схемой 3, отсутствие
override сохраняет старый envelope. Нет downgrade-повтора POST при неизвестной схеме.
Сервер проверяет service credential, точную Identity, alias и ограниченные бюджеты.
Отдельный bounded UTC skew относится только к уведомлениям, не защищает команды
от replay и не отменяет проверку TLS.

## Команды и durable state

Actor/chat, target Identity и scopes проверяются перед admission. Команда привязана
к конкретной сессии, epoch, request и claim. Выбор по единственному **живому** instance
не используется. Имя callback и flags read_only/idempotent сами не дают прав.
Не предусмотрены произвольный shell/eval, неявный broadcast и exactly-once.

Hub/client/source SQLite имеют одного локального владельца, bounded records/streams/
audit/payload и OS locks. История source cursors/high-water сохраняется после cleanup,
чтобы старый provider event не исполнился повторно. Проверка revision перед STARTED
атомарна. Новый процесс получает новое поколение; reconnect не переоткрывает journal,
не сбрасывает cursors и не переиспользует старую generation после process restart.

Timeout callbacks не означает остановку потока/внешнего действия. Worker и execution
slot остаются заняты до фактического завершения. Старый STARTED после crash становится
UNKNOWN и удерживает неопределённость. Истечение lease/timeout не освобождает такое
исполнение. Повторяется только доставка готового результата, не вызов callback.
Sync callbacks и validators имеют один worker; async — loop async-приложения.

Одна heartbeat/reconnect задача после успешного начального старта: bounded jittered
backoff, один candidate nonce, ожидание завершения poll/callback и исходов. Новая
сессия открывается только после урегулирования результатов. Поздний результат старого
epoch получает ACK лишь при точном совпадении уже durable исхода и текущих правах
principal на Identity; не может записать новый исход или освободить execution.
Conflicts/UNKNOWN блокируют восстановление, а не скрыто меняют результат.

Административная resolution — только offline list/export/preview/apply, остановленные
владельцы, точный client COMPLETED против hub UNKNOWN. SQLite schema 2 сохраняет
отдельное acceptance, fencing старых handles, оригинальный UNKNOWN/owner/cursors.
Схема 1 мигрирует на open, старые runtimes схему 2 отвергают. Нет HTTP admin endpoint,
ручного локального ACK, удаления журналов или повторного callback.

Command wire schema 2 расширяет registration/request/grant явным display mode;
отсутствие mode сохраняет schema 1/hash. Results/receipts не меняются. Режим ответа
берётся из исходного durable request, не более новой регистрации.

Схема JSON 2 меняет имена полей и вкладывает полные Identity в
`app_clients[].instances`. Загрузчик разворачивает их в прежние SourceTargets,
CommandPrincipal и CommandAccess. Имена экземпляров глобально уникальны;
каждая Identity закреплена ровно за одним клиентом. `source_name` хранится в
системе как прежний source_id. Наборы `command_sets` (в JSON 1 — `scope_sets`)
разрешаются до создания моделей как неизменяемые frozenset. Права клиента и
права отправителя проверяются независимо. Wire и SQLite используют прежние схемы.

В схеме 2 также можно явно сослаться на имена получателей из
`notifications.config`. Загрузчик строит для owner alerts отдельные прямые
каналы. Ссылка действует на этапе загрузки JSON и не требует работающего
notification listener. Загрузчики по-прежнему читают документы схемы 1.

## Время и transport

TrustedClock опирается на явный trusted UTC interval, монотонный остаток, max age
120 секунд, TTL anchor 300 секунд, uncertainty до 5 секунд и drift 100 ppm.
Defaults: UTCTime и TimeAPI JSON с явным допущением accuracy одна секунда на источник,
не обещанием точности провайдера. trusted_time заменяет список целиком (1–4); дополнений
из окружения нет. Все источники опрашиваются параллельно с timeout до 3 секунд каждый,
внутри прежнего общего пятисекундного бюджета hub. Слишком широкий интервал отбрасывается
до выбора резерва. Пригодные интервалы приводятся к общему монотонному моменту;
непересечение блокирует обновление, без усреднения/большинства. Выбранное показание
сохраняет исходный observed_at; окончание опроса других источников не омолаживает его.

Действительный anchor сохраняется во время refresh и после классифицированного временного
отказа (timeout/DNS/connect/HTTP 429/5xx/избыточная сетевая погрешность) либо отмены refresh.
TTL и drift продолжают проверяться, observed_at не меняется. Ошибочный ответ, TLS,
конфликт или неклассифицированный отказ при отсутствии пригодного резерва инвалидируют
anchor. Нет fallback на часы ОС, произвольный HTTP Date или неуказанный origin.
Период обновления 60 секунд; после отказов bounded backoff 15/30/60 без новых фоновых
owners и без очередей. Текущая готовность anchor отделена от последней ошибки refresh.
Safe time_health проходит allowlist на IPC; динамические elapsed/uncertainty не вызывают
новую log-запись при каждом heartbeat. Wire/hash/SQLite и проверки команды неизменны.

HTTP не сериализует произвольные exception text/notes/traceback. Ошибки ограничены
allowlisted code/status/reason. TLS локально сохраняет error_kind/verify_code/
tls_reason; code 10 не доказывает failing depth. Проверки сертификата/имени обязательны.
Непонятный ответ сервера не преобразуется в разрешение команды. Authentication probe
не использует business endpoints и не продлевает lease.

StoreWorker имеет один реальный executor operation. Hub contention проходит через
bounded FIFO (default 64, максимум 256) с общим admission/execution timeout.
Отменённая ожидающая операция не передаётся в store; уже выполняющаяся операция держит gate
до реального завершения. Клиент/source допускают немедленный busy; busy_reason
отличает причины, но не меняет старый верхнеуровневый command status.
Journal summaries читаются на той же executor lane; ошибка наблюдения не меняет
исход операции/commit. Status читает только кэш, age не обнуляется чтением.

## Процессы, deployment и службы

Manager владеет только свежими process handles, не PID из старого файла. Windows x64
использует kill-on-close Jobs, Linux — gated parent-death bootstrap. Child стартует
под защитой ОС до получения settings. Startup имеет rollback, shutdown — сроки,
restart — конечный бюджет; config/auth/ownership/storage не лечатся restart.

Control — private numeric loopback, per-generation/per-child tokens и защищённые файлы.
control/logs/state/CA не должны перекрываться. Перед изменением ACL своей log_dir
manager отвергает чужие файлы. Это проверка использования выделенной папки, не
защита от администратора, умышленно меняющего filesystem после проверки.
Журнал manager лениво выбирает файл местного календарного дня в год/месяц;
ротация по размеру ограничена внутри дня. Проверка владения принимает старые
плоские журналы и строгое календарное дерево, запрещает ссылки и чужие файлы.
Хранение дней не ограничивается автоматически; обход ограничен 100000 элементами.

Deploy offline, dry-run без записи, existing files не перезаписывает, proposals
отдельны. Не открывает journals, не читает environment secrets и не запускает service.
Новый комплект хранит рабочие конфиги в config/, примеры — в config/examples/;
пути шаблонов рассчитаны на рабочие копии в config. Control/data/logs/logo/CA
не переносятся в config. Launchers/systemd указывают новый путь общего JSON.
Прежний корневой gateway_server.local.json блокирует обычный deploy до записи;
разрешены отдельные update-templates proposals. Миграция service binding, относительных
путей и старого tray-контроллера — явная операция владельца, не действие deploy.
Managed Caddy требует явного filesystem storage и проверяет local admin API;
external не принадлежит manager. Публичный HTTPS проверяется с клиента отдельно.

Windows service binding включает binary/config/account/оператора. Виртуальный
service account без пароля, минимальные ACL, partial grants не сбрасываются remove.
Проверка installer держит точный read-only byte lock старого manager.lock; отказ
доступа не равен занятому lock. Существующие grants проверяются на всём нужном дереве.
GUI — отдельный controller пользователя, служба всегда Session 0/headless. UI не
создаёт второй manager и не останавливает службу при выходе пользователя.

Обновление трея отделено от lifecycle службы. User-session lock остаётся прежним;
закрытые sidecar-записи содержат только версию и случайное поколение контроллера.
start/sync-tray сравнивают версии, restart-tray явно запрашивает замену. Запрос
принимается только своим поколением; остаток от прежнего запуска игнорируется.
Контроллер сначала закрывает GUI и освобождает lock, затем сам запрашивает новую
копию. CLI ждёт не более восьми секунд; принятый запрос может завершиться позже.
PID не используются для замены или убийства процессов. Никакие gateway/journal/
SCM stop/start не вызываются. Прежние контроллеры без протокола требуют одного
ручного перехода; отсутствие поддержки не выдаётся за успешный restart.

## Изменение контрактов

Источники команд сохраняют независимые текущие отказы receive/reply, последний
исторический отказ и счётчики. Локальный status/heartbeat передаёт до восьми
`source_health` с номерами из порядка конфигурации, видом провайдера и фиксированными
признаками HTTP/DNS/timeout/connection/TLS/storage/hub. Безопасные поля повторно
проверяются на границе IPC, в doctor и перед owner alerts; произвольные данные
провайдера не допускаются. Heartbeat/status ограничены 32 KiB, управляющий запрос
остаётся 4 KiB; публичные command wire, хеши, схемы SQLite и авторизация не меняются.
В приватном heartbeat дочерний процесс отдельно передаёт проверенные source_id
для оповещений владельцу. Manager исключает их из status, doctor и журнала.
Известный отказ адаптера останавливает его читатель; ошибки общего hub, владения
журналом и неожиданный выход цикла остаются критическими. При исправном hub,
достоверном времени и хотя бы одном готовом читателе source_partial разрешает
начальный запуск со статусом degraded. Откат при отказе всех читателей сохраняется.
Журнал переходов исключает меняющиеся счётчики. Оповещения объясняют сбой на английском,
объединяют повторы в cooldown и измеряют восстановление монотонными часами manager.
Необязательная grace_period задерживает только owner alerts о временном отказе
источника команд или trusted time. Health и журнал переходов отражают отказ сразу;
проверки времени и авторизации не ослабляются. Восстановление до выдержки не создаёт
сообщения, если об отказе ещё не сообщали. Смена временной причины не сбрасывает срок.
Первый проход проверки готовности компонентов ставит одно оповещение о запуске.
Оно отмечает допустимый degraded и отправляется через те же прямые очереди.
Повторы heartbeat и восстановление дочернего процесса его не дублируют.
Плановый stop без ошибки supervisor/startup ставит одно отдельное сообщение до
закрытия компонентов, минуя cooldown/grace_period. Доставка идёт через прежние
прямые bounded очереди с прежним двухсекундным close; гарантий доставки при завершении
ОС/сети нет. Ошибка enqueue/close оповещений не отменяет остальную очистку ресурсов.

При доработках сохраняйте эти инварианты и wire/hash/schema совместимость либо
явно проектируйте миграцию. Обновляйте этот документ и соответствующие тесты,
не создавайте новую хронологию в README. Открытые изменения — [BACKLOG](../BACKLOG.md).
