# Совместный запуск hub, источников команд и постоянных журналов.
#
# Version 1.1.1
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> CommandGateway: Владелец сервера, времени и всех источников команд
#    Конструктор:
#    -> __init__(): Объединение hub, журнала и провайдеров перед запуском
#    Интерфейс:
#    -> start(): Открытие ресурсов до начала приёма команд
#    -> stats(): Чтение счётчиков и состояния источника
#    -> close(): Остановка фоновой работы и закрытие принадлежащих объекту ресурсов


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import asyncio
import ssl
from dataclasses import asdict
from secrets import token_hex
from typing import Any

from remote_watch.adapters.ntfy_commands import NtfyCommandConfig, NtfyCommandProvider
from remote_watch.adapters.telegram_commands import TelegramCommandConfig, TelegramCommandProvider
from remote_watch.adapters.trusted_time import RedundantTimeSource
from remote_watch.commands._worker import StoreWorker
from remote_watch.commands.hub import CommandHub
from remote_watch.commands.source import CommandSourceRunner
from remote_watch.commands.source_health import validate_source_health
from remote_watch.commands.source_store import ProcessLock, SourceJournal
from remote_watch.commands.sqlite_store import SQLiteCommandStore
from remote_watch.commands.storage import StoreRole
from remote_watch.commands.time import TimeSource, TrustedClock
from remote_watch.gateway.command_config import CommandGatewayConfig
from remote_watch.gateway.command_server import CommandHubServer

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Владелец сервера, времени и всех источников команд
#------------------------------------------------------------------------------------------------------------------
class CommandGateway:
    """
    Own the command listener, trusted time, durable journals and explicitly enabled provider readers.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        config: CommandGatewayConfig,
        *,
        time_source: TimeSource | None = None,
        ) -> None:

        """
        Compose resources lazily while retaining command-only authorization boundaries.

        :param config: Explicit credentials, access rules and finite limits.
        :type config: CommandGatewayConfig

        :param time_source: Injected UTC provider; None selects the configured redundant sources.
        :type time_source: TimeSource | None
        """

        # config — явные учётные данные, права и конечные пределы.
        # time_source — источник UTC; None выбирает резервируемый набор из конфига.

        self.config = config
        epoch = token_hex(16)
        store = SQLiteCommandStore(config.state_dir / "hub.sqlite", owner_id="command-hub",
                                   generation=epoch, role=StoreRole.HUB)
        self._time_source = RedundantTimeSource(config.time_sources) if time_source is None else time_source
        self.hub = CommandHub(config.hub, store, epoch=epoch, trusted_clock=TrustedClock(),
                              time_source=self._time_source)
        self.server = CommandHubServer(self.hub)
        self._owner = StoreWorker(ProcessLock(config.state_dir / "gateway.lock"), 3.0)
        self.sources: list[CommandSourceRunner] = []
        self._started = self._closed = False

        for binding in config.providers:
            provider = (NtfyCommandProvider(binding.settings) if isinstance(binding.settings, NtfyCommandConfig)
                        else TelegramCommandProvider(binding.settings))
            policy = next(source for source in config.hub.sources if source.source_id == binding.source_id)
            journal = SourceJournal(config.state_dir / (binding.source_id + ".source.sqlite"))
            self.sources.append(CommandSourceRunner(self.hub, policy, config.targets, provider, journal,
                short_commands=isinstance(binding.settings, TelegramCommandConfig),
                command_display_mode=binding.command_display_mode))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Открытие ресурсов до начала приёма команд
    #--------------------------------------------------------------------------------------------------------------
    async def start(
        self,
        *,
        host: str = '127.0.0.1',
        port: int = 8766,
        ssl_context: ssl.SSLContext | None = None,
        allow_loopback_http: bool = False,
        ) -> None:

        """
        Acquire ownership and validate journals before activating the available command sources.

        :param host: Explicit listener address.
        :type host: str

        :param port: Listener port; zero requests a free local port.
        :type port: int

        :param ssl_context: TLS context; clients must require certificate and hostname verification.
        :type ssl_context: ssl.SSLContext | None

        :param allow_loopback_http: Explicit permission for plaintext numeric loopback only.
        :type allow_loopback_http: bool
        """

        # host — явный адрес прослушивания сервера.
        # port — порт сервера; ноль выбирает свободный локальный порт.
        # ssl_context — контекст TLS; клиент обязан проверять сертификат и имя сервера.
        # allow_loopback_http — явное разрешение HTTP только на числовом loopback-адресе.

        if self._started or self._closed:
            raise RuntimeError("command gateway closed or started")

        try:
            await self._owner.open()
            await self.server.start(host=host, port=port, ssl_context=ssl_context,
                                     allow_loopback_http=allow_loopback_http)
            for source in self.sources:
                await source.start(activate=False, isolate_provider_failure=True)
            for source in self.sources:
                if not source.stats.closed:
                    source.activate()
            self._started = True
        except BaseException:
            await self.close()
            raise
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Чтение счётчиков и состояния источника
    #--------------------------------------------------------------------------------------------------------------
    def stats(
        self,
        ) -> dict[str, Any]:

        """
        Return aggregate counters and fixed error codes without source names or identities.

        :return: Local readiness, fixed failure reasons and aggregate source counters.
        :rtype: dict[str, Any]
        """

        hub = self.hub.health()
        sources = [asdict(source.stats) for source in self.sources]
        source_health = validate_source_health([
            {"index": index, "provider": "ntfy" if isinstance(binding.settings, NtfyCommandConfig) else "telegram",
             "ready": source["ready"], "receive": source["receive_failure"], "reply": source["reply_failure"],
             "last_failure": source["last_failure"], "failures": source["failures"],
             "recoveries": source["recoveries"]}
            for index, (binding, source) in enumerate(zip(self.config.providers, sources), 1)])
        stopped = [source for source in sources if source["closed"]]
        fatal_source = bool(stopped) and (len(stopped) == len(sources)
                                         or any(not source["provider_stopped"] for source in stopped))
        reason = hub["reason"]
        if self._closed:
            reason = "closed"
        elif fatal_source and not hub["fatal"]:
            reason = "source_stopped"
        elif not self._started:
            reason = "not_started"
        elif reason is None and stopped and any(source["ready"] for source in sources):
            reason = "source_partial"
        elif reason is None and any(not source["ready"] for source in sources):
            reason = "source_unavailable"

        # Открытый listener сам по себе не означает пригодность времени и источников.
        # Статистика не запускает сетевых проб и не открывает журнал вторым владельцем.
        return {"closed": self._closed, "ready": reason is None, "reason": reason,
                "fatal": hub["fatal"] or (self._started and not self._closed and fatal_source),
                "hub": hub, "sources": sources,
                "source_health": source_health,
                "time_health": (self._time_source.stats() if isinstance(self._time_source, RedundantTimeSource)
                                else {"selected": None, "refresh_error": None, "sources": []}),
                "journals": {"hub": self.hub.journal_status,
                             "sources": [source.journal_status for source in self.sources]}}
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Остановка фоновой работы и закрытие принадлежащих объекту ресурсов
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Stop provider consumption before closing the hub and releasing process ownership.
        """

        if self._closed:
            return

        self._closed = True

        try:
            # Число sources ограничено конфигурацией. Их остановки независимы и
            # не превращают восемь последовательных сетевых timeout в общее ожидание.
            await asyncio.gather(*(source.close() for source in self.sources), return_exceptions=True)
        finally:
            try:
                await self.server.close()
            finally:
                await self._owner.close(5)
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль command_service не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
