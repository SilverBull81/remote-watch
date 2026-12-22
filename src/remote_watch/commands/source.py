# Приём команд от провайдеров и независимая доставка сохранённых результатов.
#
# Version 1.1.1
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> SourceStats: Счётчики источника без приватных данных
#
# -> CommandSourceRunner: Связь одного провайдера с постоянным журналом и hub
#    Конструктор:
#    -> __init__(): Привязка провайдера и журнала к одному источнику
#    Интерфейс:
#    -> stats(): Чтение счётчиков и состояния источника
#    -> journal_status(): Кэш сводки журнала источника
#    -> start(): Открытие ресурсов до начала приёма команд
#    -> activate(): Начало приёма после проверки всех источников
#    -> close(): Остановка фоновой работы и закрытие принадлежащих объекту ресурсов
#    -> step(): Обработка сохранённого решения либо одной порции событий
#    Служебные методы:
#    -> _prepare(): Проверка прав и выбор точной живой сессии
#    -> _commit(): Завершение сохранённого решения без выбора новой сессии
#    -> _receive(): Получение событий с конечными паузами после отказа
#    -> _respond(): Доставка сохранённых ответов без повторного callback
#    -> _record_failure(): Сохранение этапа и безопасных признаков отказа.
#    -> _recovered(): Снятие текущего отказа без удаления истории.
#    -> _finished(): Учёт неожиданного завершения фоновой задачи


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_hex

from remote_watch._credentials import CredentialError
from remote_watch._validation import require_number
from remote_watch.commands._worker import StoreWorker
from remote_watch.commands.hub import CommandHub
from remote_watch.commands.hub_config import CommandSource
from remote_watch.commands.protocol import CommandRef, CommandRequest
from remote_watch.commands.source_health import source_failure
from remote_watch.commands.source_protocol import (
    CommandProvider,
    SourceEvent,
    SourcePending,
    SourceTargets,
    bound_source_text,
    parse_source_command,
    source_result_text,
)
from remote_watch.commands.source_store import SourceJournal
from remote_watch.commands.time import FreshnessReason
from remote_watch.commands.transport import CommandError

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Счётчики источника без приватных данных
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class SourceStats:
    """
    Expose operational health without incoming text, targets or credentials.

    :param accepted: Number of accepted commands.
    :type accepted: int

    :param ignored: Number of source events ignored or rejected before submission.
    :type ignored: int

    :param replies: Number of replies accepted by the provider, not confirmed phone displays.
    :type replies: int

    :param closed: Whether this component has stopped admitting new work.
    :type closed: bool

    :param last_error: Last historical error; successful recovery does not erase it.
    :type last_error: str | None

    :param ready: Current observed readiness, independently of historical failures.
    :type ready: bool

    :param receive_error: Current command-source receive failure, or None.
    :type receive_error: str | None

    :param reply_error: Current persisted-result reply failure, or None.
    :type reply_error: str | None

    :param receive_failure: Current receive-loop failure details, or None.
    :type receive_failure: dict | None

    :param reply_failure: Current result-delivery failure details, or None.
    :type reply_failure: dict | None

    :param last_failure: Last historical failure details, retained after recovery.
    :type last_failure: dict | None

    :param failures: Number of observed failed operations in this process.
    :type failures: int

    :param recoveries: Number of loop recoveries after a recorded failure.
    :type recoveries: int

    :param provider_stopped: Whether a known local provider failure stopped this reader.
    :type provider_stopped: bool
    """

    accepted: int           # Команды, впервые принятые hub в текущем запуске.
    ignored: int            # События без принятой команды, включая повторы и отказы.
    replies: int            # Ответы, принятые провайдером; не подтверждение показа на телефоне.
    closed: bool            # Получатель больше не принимает события.
    last_error: str | None  # Последний фиксированный код отказа без его приватных деталей.
    ready: bool = True      # Текущая работа обоих циклов; история ошибок не мешает восстановлению.
    receive_error: str | None = None  # Текущий отказ приёма, отдельно от доставки ответов.
    reply_error: str | None = None  # Текущий отказ цикла доставки сохранённых результатов.
    receive_failure: dict | None = None  # Этап и безопасные признаки текущего отказа приёма.
    reply_failure: dict | None = None    # Признаки отказа доставки результата, отдельно от приёма.
    last_failure: dict | None = None     # Последний исторический отказ сохраняется после восстановления.
    failures: int = 0                    # Число неудачных операций в текущем запуске.
    recoveries: int = 0                  # Число восстановлений циклов после отказа.
    provider_stopped: bool = False       # Читатель остановлен из-за отказа своего провайдера.
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Связь одного провайдера с постоянным журналом и hub
#------------------------------------------------------------------------------------------------------------------
class CommandSourceRunner:
    """
    Bridge one provider to the hub using a durable checkpoint and separate bounded reply loop.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        hub: CommandHub,
        policy: CommandSource,
        targets: SourceTargets,
        provider: CommandProvider,
        journal: SourceJournal,
        *,
        retry_interval: float = 2.0,
        short_commands: bool = False,
        command_display_mode: str = "full",
        ) -> None:

        """
        Bind explicit source ownership without opening journals or contacting the provider.

        :param hub: Independently configured command hub.
        :type hub: CommandHub

        :param policy: Explicit source authorization rules configured on the hub.
        :type policy: CommandSource

        :param targets: Explicit unique aliases for complete application identities.
        :type targets: SourceTargets

        :param provider: Protocol implementation for one independently owned provider stream.
        :type provider: CommandProvider

        :param journal: Durable bounded journal belonging only to this source.
        :type journal: SourceJournal

        :param retry_interval: Finite delay before the next failed-operation attempt, seconds.
        :type retry_interval: float

        :param short_commands: Enable implicit-target commands for a provider supporting Telegram syntax.
        :type short_commands: bool

        :param command_display_mode: Default result presentation when the client does not select one.
        :type command_display_mode: str
        """

        # hub — отдельно настроенный командный hub.
        # policy — явные права источника, заданные на hub.
        # targets — явные уникальные адреса с полными Identity приложений.
        # provider — реализация протокола одного отдельно принадлежащего потока событий.
        # journal — постоянный ограниченный журнал только этого источника.
        # retry_interval — конечная пауза перед повтором операции после отказа, секунды.
        # short_commands — короткий синтаксис при неизменных ACL и привязке к сессии.
        # command_display_mode — оформление ответов, отдельное от notification-каналов.

        if policy not in hub.config.sources:
            raise ValueError("source policy differs from hub")

        if any(rule.identity not in targets.aliases.values() for rule in policy.access):
            raise ValueError("source target alias missing")

        require_number(retry_interval, "source retry interval")

        if retry_interval > 60:
            raise ValueError("source retry interval")

        if type(short_commands) is not bool:
            raise ValueError("invalid short command mode")

        self._short_commands = short_commands
        if command_display_mode not in ("full", "compact", "text"):
            raise ValueError("invalid command display mode")

        self._display_mode = command_display_mode
        self.hub = hub
        self.policy = policy
        self.targets = targets
        self.provider = provider
        self._worker = StoreWorker(journal, 3.0)
        self._retry = retry_interval
        self._tasks: tuple[asyncio.Task, ...] = ()
        self._stopping = False
        self._provider_stopped = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._accepted = self._ignored = self._replies = 0
        self._error: str | None = None
        self._receive_error: str | None = None
        self._reply_error: str | None = None
        self._receive_stage = "storage"
        self._receive_failure: dict | None = None
        self._reply_failure: dict | None = None
        self._last_failure: dict | None = None
        self._failures = self._recoveries = 0
        self._reply_position = 0
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Чтение счётчиков и состояния источника
    #--------------------------------------------------------------------------------------------------------------
    @property
    def stats(
        self,
        ) -> SourceStats:

        """
        Read bounded process counters and whether the source has stopped.

        :return: Counters and source health without private message content.
        :rtype: SourceStats
        """

        for task in self._tasks:
            if task.done():
                self._finished(task)

        return SourceStats(accepted=self._accepted, ignored=self._ignored, replies=self._replies,
                           closed=self._stopping, last_error=self._error,
                           ready=bool(self._tasks) and not self._stopping
                           and self._receive_error is None and self._reply_error is None,
                           receive_error=self._receive_error, reply_error=self._reply_error,
                           receive_failure=dict(self._receive_failure) if self._receive_failure else None,
                           reply_failure=dict(self._reply_failure) if self._reply_failure else None,
                           last_failure=dict(self._last_failure) if self._last_failure else None,
                           failures=self._failures, recoveries=self._recoveries,
                           provider_stopped=self._provider_stopped)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Кэш сводки журнала источника
    #--------------------------------------------------------------------------------------------------------------
    @property
    def journal_status(
        self,
        ) -> dict:

        """
        Read cached replay and pending counts without provider or storage operations.

        :return: Safe observation of this source's journal.
        :rtype: dict
        """

        return self._worker.journal_status()
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Открытие ресурсов до начала приёма команд
    #--------------------------------------------------------------------------------------------------------------
    async def start(
        self,
        *,
        activate: bool = True,
        isolate_provider_failure: bool = False,
        ) -> None:

        """
        Open the exclusive journal before contacting or acknowledging the provider.

        :param activate: Whether to begin consuming after startup validation.
        :type activate: bool

        :param isolate_provider_failure: Whether a classified provider-open failure may stop only this reader.
        :type isolate_provider_failure: bool
        """

        # activate — начинать ли приём сразу после проверки источника.
        # isolate_provider_failure — разрешает запуск других читателей после полного закрытия этого.

        if self._loop is not None or self._stopping:
            raise CommandError("closed")

        self._loop = asyncio.get_running_loop()
        opening_provider = False

        try:
            await self._worker.open()
            opening_provider = True
            fingerprint = await self.provider.open()
            opening_provider = False
            owner = sha256((self.policy.source_id + "\0" + fingerprint).encode("utf-8")).hexdigest()
            reader_key = sha256(fingerprint.encode("utf-8")).hexdigest()
            await self._worker.call(lambda: self._worker.store.bind(owner, reader_key))
            position, _, pending = await self._worker.call(self._worker.store.state)
            cursor = await self.hub.source_cursor(self.policy.token)
            if cursor != position and (pending is None or cursor != pending.position):
                raise CommandError("conflict")
            if activate:
                self.activate()
        except BaseException as error:
            await self.close()
            if (isolate_provider_failure and opening_provider
                    and isinstance(error, (CommandError, CredentialError))):
                # Изолируем ошибку адаптера после успешной очистки. Ошибки журнала,
                # общей авторизации hub и отмена запуска проходят наверх.
                failure = error if isinstance(error, CommandError) else CommandError("denied")
                self._record_failure("receive", failure, "provider_open")
                self._provider_stopped = True
                return
            raise
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Начало приёма после проверки всех источников
    #--------------------------------------------------------------------------------------------------------------
    def activate(
        self,
        ) -> None:

        """
        Begin consuming only after all gateway sources have passed startup validation.
        """

        if self._loop is None or self._stopping or self._tasks:
            raise CommandError("closed")

        self._tasks = (asyncio.create_task(self._receive()), asyncio.create_task(self._respond()))

        for task in self._tasks:
            task.add_done_callback(self._finished)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Остановка фоновой работы и закрытие принадлежащих объекту ресурсов
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Stop both loops before closing the provider and its durable source journal.
        """

        self._stopping = True

        for task in self._tasks:
            task.cancel()

        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)

        try:
            await asyncio.wait_for(self.provider.close(), 5)
        finally:
            await self._worker.close(5)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Обработка сохранённого решения либо одной порции событий
    #--------------------------------------------------------------------------------------------------------------
    async def step(
        self,
        ) -> None:

        """
        Process one bounded provider batch, always completing a previously persisted decision first.
        """

        journal = self._worker.store
        self._receive_stage = "hub"
        cutoff = self.hub.source_cutoff(self.policy.token)
        self._receive_stage = "storage"
        await self._worker.call(lambda: journal.prune(cutoff))
        _, cursor, pending = await self._worker.call(journal.state)

        if pending is not None:
            # Решение могло сохраниться до сбоя, а ответ hub — потеряться.
            # Не читаем следующее событие и не выбираем сессию повторно.
            await self._commit(pending)
            return

        self._receive_stage = "provider_poll"
        events = await self.provider.poll(cursor)

        if type(events) is not tuple or len(events) > 32:
            raise CommandError("invalid")

        for event in events:
            if type(event) is not SourceEvent:
                raise CommandError("invalid")
            self._receive_stage = "storage"
            if await self._worker.call(lambda: journal.contains(event.event_id)):
                # ID уже обработан: перемещаем только позицию провайдера.
                # Новый command_id здесь создал бы повтор побочного действия.
                await self._worker.call(lambda: journal.skip_duplicate(event.event_id))
                self._receive_stage = "provider_ack"
                await self.provider.acknowledge(event.event_id)
                self._ignored += 1
                continue
            position, _, _ = await self._worker.call(journal.state)
            retired = await self._worker.call(lambda: journal.retired(event.message_date))
            pending = (SourcePending(position=position + 1, event=event, request=None)
                       if retired else self._prepare(event, position + 1))
            self._receive_stage = "storage"
            await self._worker.call(lambda: journal.reserve(pending))
            await self._commit(pending)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Проверка прав и выбор точной живой сессии
    #--------------------------------------------------------------------------------------------------------------
    def _prepare(
        self,
        event: SourceEvent,
        position: int,
        ) -> SourcePending:

        """
        Authenticate routing fields and bind one live session before persisting the decision.

        :param event: Bounded provider event with authenticated routing fields.
        :type event: SourceEvent

        :param position: Monotonically increasing local source position.
        :type position: int

        :return: Durable decision bound to the original provider event and target session.
        :rtype: SourcePending
        """

        # event — ограниченное событие с проверенными полями маршрутизации.
        # position — собственная возрастающая позиция источника.

        rules = tuple(rule for rule in self.policy.access if rule.actor_id == event.actor_id
                      and rule.conversation_id == event.conversation_id)
        request = None
        notice = None
        short_help = False

        if rules and event.text is not None:
            try:
                alias, name, arguments = parse_source_command(event.text, short_commands=self._short_commands)
                first = shlex.split(event.text, comments=False, posix=True)[0]
                short = (self._short_commands and first != "/rw") or first.casefold() in {"help", "/help"}
                allowed = [key for key, identity in self.targets.aliases.items()
                           if any(rule.identity == identity for rule in rules)]
                # Список определяется конфигурацией ACL, а не текущей доступностью
                # приложений. Отключение второго instance не меняет адрес команды.
                if short and len(allowed) == 1:
                    alias = allowed[0]
                if alias is None:
                    notice = "Configured applications:\n" + "\n".join("-> " + item for item in allowed)
                    notice += "\nHelp: /rw app_name or /help"
                    if short and len(allowed) > 1:
                        notice += "\nSelect an application explicitly: /rw app_name"
                else:
                    identity = self.targets.aliases.get(alias)
                    if identity is None or not any(rule.identity == identity for rule in rules):
                        raise CommandError("denied")
                    names = self.hub.commands_for(
                        self.policy.token, identity, event.actor_id, event.conversation_id)
                    if name is None:
                        notice = "Allowed Bot Commands:\n-> /help"
                        notice += "".join("\n-> /" + item for item in names if item != "help")
                        if not short:
                            notice += f"\nUsage: /rw {alias} command [arg_name=value]"
                        short_help = True
                    elif name not in names:
                        raise CommandError("denied")
                    else:
                        session = self.hub.target(self.policy.token, identity)
                        ref = CommandRef(identity=identity, session_id=session.session_id,
                                         hub_epoch=session.hub_epoch, command_id=token_hex(16))
                        request = CommandRequest(ref=ref, source_id=self.policy.source_id,
                            source_event_id=event.event_id, actor_id=event.actor_id,
                            conversation_id=event.conversation_id, name=name, arguments=arguments,
                            command_display_mode=self.hub.response_mode_for(self.policy.token, ref))
            except (ValueError, TypeError):
                notice = "Invalid command. Usage: /rw app_name command [arg_name=value]. Help: /rw or /help"
            except CommandError as error:
                notice = "Application unavailable." if error.code == "stale_session" else "Command not allowed."

        return SourcePending(position=position, event=event, request=request,
                             notice=notice if notice is None or short_help else bound_source_text(notice))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Завершение сохранённого решения без выбора новой сессии
    #--------------------------------------------------------------------------------------------------------------
    async def _commit(
        self,
        pending: SourcePending,
        ) -> None:

        """
        Finish the same journalled decision across response loss without choosing a new session.

        :param pending: Previously selected request and its original provider event.
        :type pending: SourcePending
        """

        # pending — выбранный запрос вместе с исходным событием провайдера.

        self._receive_stage = "storage"
        retired = await self._worker.call(lambda: self._worker.store.retired(pending.event.message_date))

        self._receive_stage = "hub"
        if pending.request is None or retired:
            admitted = await self.hub.skip_source(self.policy.token, position=pending.position,
                                                  expected_cursor=pending.position - 1)
        else:
            admitted = await self.hub.submit(self.policy.token, pending.request, position=pending.position,
                expected_cursor=pending.position - 1, message_date=pending.event.message_date)

        if admitted.cursor != pending.position:
            raise CommandError("conflict")

        self._receive_stage = "storage"
        await self._worker.call(lambda: self._worker.store.commit(pending))

        # Подтверждение провайдеру идёт последним. Если его ответ потеряется,
        # повторное чтение найдёт уже сохранённый ID в журнале источника.
        self._receive_stage = "provider_ack"
        await self.provider.acknowledge(pending.event.event_id)

        if admitted.inserted:
            self._accepted += 1
        else:
            self._ignored += 1

        notice = pending.notice

        if pending.request is not None and admitted.command is None:
            # Отсеянное по границе журнала событие также уже просрочено. Для
            # остальных отказов берём только причину нового решения от hub.
            reason = FreshnessReason.TOO_OLD if retired else admitted.freshness_reason
            notice = {
                FreshnessReason.TIME_UNAVAILABLE: "Command rejected: trusted time is temporarily unavailable. "
                "Send a new command once the gateway recovers.",
                FreshnessReason.TOO_OLD: "Command rejected: the message is too old. Send a new command.",
                FreshnessReason.FUTURE: "Command rejected: the message timestamp is ahead of the gateway's "
                "trusted time. Try a new command. If this repeats, contact the gateway operator.",
            }.get(reason, "Command rejected: authorization, freshness or trusted time check failed.")

        if notice is not None and pending.event.conversation_id is not None:
            self._receive_stage = "provider_reply"
            # Справка/отказ не запускают приложение. Их ответ — одна попытка после
            # постоянного решения; потеря такого ответа не повторяет входящую команду.
            # Все разрешённые команды должны попасть в справку. Максимум 64 имени
            # по 64 ASCII-символа помещаются в две ограниченные страницы, без усечения строки.
            prefix = "Allowed Bot Commands:\n"
            if notice.startswith(prefix):
                page = prefix.rstrip()
                for line in notice[len(prefix):].splitlines():
                    if len((page + "\n" + line).encode("utf-8")) > 3800:
                        await self.provider.reply(pending.event.conversation_id, page)
                        page = prefix.rstrip()
                    page += "\n" + line
                await self.provider.reply(pending.event.conversation_id, page)
            else:
                await self.provider.reply(pending.event.conversation_id, bound_source_text(notice))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Получение событий с конечными паузами после отказа
    #--------------------------------------------------------------------------------------------------------------
    async def _receive(
        self,
        ) -> None:

        """
        Poll with a finite pause and close admission on permanent source failures.
        """

        while not self._stopping:
            try:
                await self.step()
                self._recovered("receive")
                await asyncio.sleep(0.1)
            except CommandError as error:
                self._record_failure("receive", error, self._receive_stage)
                if error.code not in ("busy", "capacity", "unavailable"):
                    self._provider_stopped = self._receive_stage in {
                        "provider_poll", "provider_ack", "provider_reply",
                    }
                    self._stopping = True
                    return
                await asyncio.sleep(self._retry)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Доставка сохранённых ответов без повторного callback
    #--------------------------------------------------------------------------------------------------------------
    async def _respond(
        self,
        ) -> None:

        """
        Retry retained results without rerunning callbacks or starving unrelated chats.
        """

        while not self._stopping:
            try:
                stage = "hub"
                rows = await self.hub.results(self.policy.token)
                reply_error = None
                # За проход отправляем не более 32 результатов. Начало сдвигается,
                # чтобы недоступный чат не задерживал остальные приложения.
                count = len(rows)
                batch = tuple(rows[(self._reply_position + i) % count] for i in range(min(count, 32)))
                self._reply_position = (self._reply_position + len(batch)) % max(count, 1)
                for row in batch:
                    request = row.record.request
                    # При изменении ACL прежний ответ не должен уйти исключённому получателю.
                    permitted = any(rule.actor_id == request.actor_id
                                    and rule.conversation_id == request.conversation_id
                                    and rule.identity == request.ref.identity for rule in self.policy.access)
                    if not permitted:
                        continue
                    try:
                        stage = "provider_reply"
                        await self.provider.reply(
                            request.conversation_id, source_result_text(
                                request, row.record.result, mode=self._display_mode))
                        stage = "hub"
                        await self.hub.acknowledge(self.policy.token, row.record.result)
                        self._replies += 1
                    except CommandError as error:
                        self._record_failure("reply", error, stage)
                        reply_error = error.code
                        if error.code in ("busy", "unavailable"):
                            break
                if reply_error is None:
                    self._recovered("reply")
                await asyncio.sleep(self._retry)
            except CommandError as error:
                self._record_failure("reply", error, stage)
                await asyncio.sleep(self._retry)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Сохранение этапа и безопасных признаков отказа
    #--------------------------------------------------------------------------------------------------------------
    def _record_failure(
        self,
        direction: str,
        error: CommandError,
        stage: str,
        ) -> None:

        """
        Retain current and historical classification independently for both source loops.

        :param direction: Receive or reply loop selected by the runner.
        :type direction: str

        :param error: Failed operation with allowlisted diagnostics.
        :type error: CommandError

        :param stage: Operation that failed, independent of the loop direction.
        :type stage: str
        """

        # direction/error/stage — два цикла независимы: успешный poll не скрывает отказ reply.

        failure = source_failure(error, stage)
        self._error = failure["code"]
        self._last_failure = failure
        self._failures = min(2**63 - 1, self._failures + 1)
        setattr(self, "_" + direction + "_failure", failure)
        setattr(self, "_" + direction + "_error", failure["code"])
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Снятие текущего отказа без удаления истории
    #--------------------------------------------------------------------------------------------------------------
    def _recovered(
        self,
        direction: str,
        ) -> None:

        """
        Clear only one successful loop while preserving the last incident and counters.

        :param direction: Receive or reply loop that completed its current operation.
        :type direction: str
        """

        # direction — восстановление одного цикла не подтверждает работоспособность другого.

        if getattr(self, "_" + direction + "_failure") is not None:
            self._recoveries = min(2**63 - 1, self._recoveries + 1)
        setattr(self, "_" + direction + "_failure", None)
        setattr(self, "_" + direction + "_error", None)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Учёт неожиданного завершения фоновой задачи
    #--------------------------------------------------------------------------------------------------------------
    def _finished(
        self,
        task: asyncio.Task,
        ) -> None:

        """
        Consume task failures and make unexpected source termination visible to the owner.

        :param task: Completed owned asynchronous task.
        :type task: asyncio.Task
        """

        # task — завершённая асинхронная задача, принадлежащая источнику.

        if not task.cancelled():
            task.exception()

        # Штатная остановка заранее устанавливает _stopping. Во всех остальных
        # случаях даже отмена или обычный ранний return означают потерю одного loop.
        if not self._stopping:
            self._error = "unavailable"
            self._stopping = True
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль source не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
