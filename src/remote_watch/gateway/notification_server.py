# Исходящий gateway-сервер с точными правами приложений и ограниченной обработкой.
#
# Version 1.1.6
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> _GatewayParser: Безопасные ошибки командной строки
#    Интерфейс:
#    -> error(): Отказ без вывода значений аргументов
#
# -> NotificationGatewayStartupError: Безопасный этап ошибки запуска
#    Конструктор:
#    -> __init__(): Фиксация этапа запуска для локальной диагностики
#
# -> NotificationGateway: Исходящий HTTP-сервер с управляемым временем работы
#    Конструктор:
#    -> __init__(): Настройки шлюза до запуска каналов и чтения токенов
#    Интерфейс:
#    -> port(): Чтение назначенного TCP-порта
#    -> stats(): Копия счётчиков без приватных данных
#    -> start(): Подготовка каналов и запуск HTTP-сервера
#    -> close(): Ограниченное завершение и очистка
#    Служебные методы:
#    -> _check_loop(): Проверка принадлежности циклу событий
#    -> _open_channels(): Подготовка прямых каналов
#    -> _expect(): Отказ от неподдерживаемого Expect до чтения тела
#    -> _reject(): Безопасный отказ с закрытием соединения
#    -> _authenticate(): Проверка отдельного сервисного токена
#    -> _probe_status(): Готовность исходящего канала без попытки доставки
#    -> _handle(): Проверка доступа и приём ограниченного запроса
#    -> _read_body(): Чтение тела с ограничением размера
#    -> _dispatch(): Одна попытка с проверкой alias и сроков
#    -> _shutdown(): Завершение запросов и каналов в пределах общего срока
#    -> _close_channel(): Закрытие одного канала без раскрытия ошибки
#
# Функции:
# -> main(): Запуск gateway с JSON или доверенной Python-фабрикой
#
# Служебные функции:
# -> _utc_now(): Текущее время UTC
# -> _consume_task(): Чтение результата поздней очистки
# -> _serve(): Работа отдельного процесса до сигнала остановки


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import importlib
import ipaddress
import json
import logging
import math
import re
import signal
import ssl
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from remote_watch._credentials import resolve_token
from remote_watch.events import Identity
from remote_watch.gateway.doctor_protocol import ProbeEndpoint
from remote_watch.gateway.notification_config import NotificationGatewayPrincipal, NotificationGatewayServerConfig
from remote_watch.notifications._context import delivery_context
from remote_watch.notifications.channels import NotificationChannel
from remote_watch.notifications.delivery import DeliveryResult, DeliveryStatus, ResultSource
from remote_watch.notifications.gateway_protocol import (
    MAX_REQUEST_BYTES,
    NotificationGatewayRequest,
    encode_response,
)

#------------------------------------------------------------------------------------------------------------------


if TYPE_CHECKING:
    from aiohttp import web


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Текущее время UTC
#------------------------------------------------------------------------------------------------------------------
def _utc_now() -> datetime:

    """
    Read aware UTC time for expiry validation.

    :return: Current timezone-aware UTC datetime.
    :rtype: datetime
    """

    return datetime.now(timezone.utc)
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Безопасные ошибки командной строки
#------------------------------------------------------------------------------------------------------------------
class _GatewayParser(argparse.ArgumentParser):
    """
    Reject command arguments without echoing private values.
    """

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Отказ без вывода значений аргументов
    #--------------------------------------------------------------------------------------------------------------
    def error(
        self,
        message: str,
        ) -> None:

        """
        Replace argparse details with a fixed safe category.

        :param message: Original parser error; never displayed.
        :type message: str
        """

        # message - исходная ошибка argparse, которая может содержать секретный аргумент.

        self.exit(2, "Ошибка gateway: code=cli_arguments field=arguments. См. --help.\n")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Безопасный этап ошибки запуска
#------------------------------------------------------------------------------------------------------------------
class NotificationGatewayStartupError(RuntimeError):
    """
    Describe a startup stage without copying transport exceptions.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        stage: str,
        ) -> None:

        """
        Keep the fixed startup stage for local diagnostics.

        :param stage: Fixed startup stage selected by the gateway.
        :type stage: str
        """

        # stage - заданный в коде этап, без исходного текста исключения.

        self.stage = stage if stage in ("credentials", "providers", "listener") else "startup"
        super().__init__(f"gateway startup failed: {self.stage}")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Исходящий HTTP-сервер с управляемым временем работы
#------------------------------------------------------------------------------------------------------------------
class NotificationGateway:
    """
    Own a single-loop outbound server; construction has no network side effects.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        config: NotificationGatewayServerConfig,
        *,
        utc_now: Callable[[], datetime] = _utc_now,
        ) -> None:

        """
        Store validated configuration without reading tokens or starting channels.

        :param config: Validated server configuration.
        :type config: NotificationGatewayServerConfig

        :param utc_now: Aware UTC clock used for expiry checks.
        :type utc_now: Callable[[], datetime]
        """

        # config - проверенные настройки сервера.
        # utc_now - часы UTC для проверки срока уведомления.

        if not isinstance(config, NotificationGatewayServerConfig) or not callable(utc_now):
            raise TypeError("gateway requires NotificationGatewayServerConfig and a clock")

        self._config = config
        self._utc_now = utc_now
        self._state = "new"
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._channels: dict[str, NotificationChannel] = {}
        self._tokens: list[tuple[bytes, NotificationGatewayPrincipal]] = []
        self._active: set[asyncio.Task[object]] = set()
        self._principal_active: Counter[str] = Counter()
        self._busy: set[str] = set()
        self._principal_next: dict[str, float] = {}
        self._destination_next: dict[str, float] = {}
        self._counts: Counter[str] = Counter()
        self._close_task: asyncio.Task[None] | None = None
        self._start_task: asyncio.Task[object] | None = None
        self._port: int | None = None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Чтение назначенного TCP-порта
    #--------------------------------------------------------------------------------------------------------------
    @property
    def port(
        self,
        ) -> int:

        """
        Return the listening TCP port after a successful start.

        :return: Actual port assigned to the running listener.
        :rtype: int
        """

        if self._state != "running" or self._port is None:
            raise RuntimeError("gateway is not running")

        return self._port
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Копия счётчиков без приватных данных
    #--------------------------------------------------------------------------------------------------------------
    def stats(
        self,
        ) -> dict[str, int]:

        """
        Return aggregate counters without credentials, bodies or remote identifiers.

        :return: Copy of aggregate counters without identities, tokens or message text.
        :rtype: dict[str, int]
        """

        self._check_loop()
        return dict(self._counts, active=len(self._active), destinations_busy=len(self._busy))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Подготовка каналов и запуск HTTP-сервера
    #--------------------------------------------------------------------------------------------------------------
    async def start(
        self,
        *,
        host: str = '127.0.0.1',
        port: int = 8765,
        ssl_context: ssl.SSLContext | None = None,
        ) -> None:

        """
        Open providers, then listen; plaintext is restricted to numeric loopback addresses.

        :param host: Explicit bind address.
        :type host: str

        :param port: Listening port; zero asks the OS to select a free port.
        :type port: int

        :param ssl_context: Server TLS context or None for loopback HTTP.
        :type ssl_context: ssl.SSLContext | None
        """

        # host - явный адрес прослушивания.
        # port - TCP-порт; ноль выбирает свободный порт.
        # ssl_context - настройки TLS; None разрешён только на loopback.

        try:
            from aiohttp import web
        except ImportError:
            raise ImportError("install remote-watch[gateway] to run a gateway") from None

        self._check_loop()
        if self._state != "new":
            raise RuntimeError("gateway can only be started once")

        if not isinstance(host, str) or type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("invalid bind address")

        if ssl_context is not None and not isinstance(ssl_context, ssl.SSLContext):
            raise TypeError("ssl_context must be SSLContext")

        if ssl_context is None:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                raise ValueError("TLS is required outside numeric loopback")

        self._loop = asyncio.get_running_loop()
        self._state = "starting"
        self._start_task = asyncio.current_task()
        stage = "credentials"
        try:
            # Токен берётся из настроек либо читается из окружения при запуске.
            # Для поиска используем хеши; literal-токен остаётся в переданном объекте config.
            seen = set()
            for principal in self._config.principals:
                token = resolve_token(principal.token, principal.token_env, "gateway")
                digest = hashlib.sha256(token.encode("ascii")).digest()
                if digest in seen:
                    raise ValueError("gateway credentials must be distinct")
                seen.add(digest)
                self._tokens.append((digest, principal))

            stage = "providers"
            await asyncio.wait_for(self._open_channels(), self._config.startup_timeout)
            stage = "listener"
            app = web.Application(client_max_size=MAX_REQUEST_BYTES)
            # Доставка и диагностика имеют отдельные маршруты; командного контура здесь нет.
            app.router.add_post("/v1/notifications", self._handle, expect_handler=self._expect)
            probe = ProbeEndpoint("notifications", self._authenticate, self._probe_status)
            app.router.add_post("/v1/notifications/probe", probe.handle, expect_handler=self._expect)
            quiet = logging.Logger("remote_watch.gateway.http", level=logging.CRITICAL + 1)
            quiet.addHandler(logging.NullHandler())
            quiet.propagate = False
            self._runner = web.AppRunner(app, access_log=None, logger=quiet,
                handler_cancellation=True, auto_decompress=False, keepalive_timeout=2,
                max_line_size=4096, max_field_size=4096, shutdown_timeout=0.1,
                lingering_time=0, timeout_ceil_threshold=float("inf"))
            await self._runner.setup()
            self._site = web.TCPSite(self._runner, host, port, ssl_context=ssl_context, backlog=64)
            await self._site.start()
            self._port = self._runner.addresses[0][1]
            self._state = "running"
        except asyncio.CancelledError:
            await self.close()
            raise
        except Exception:
            await self.close()
            raise NotificationGatewayStartupError(stage) from None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Ограниченное завершение и очистка
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Reject new work and share one bounded cleanup task across callers.
        """

        self._check_loop()
        if self._state == "starting" and asyncio.current_task() is not self._start_task:
            raise RuntimeError("cancel and await start before closing a starting gateway")

        if self._close_task is None:
            self._state = "closing"
            self._close_task = asyncio.create_task(self._shutdown())

        # Отмена ожидающего владельца не отменяет уже начатое освобождение ресурсов.
        await asyncio.shield(self._close_task)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Проверка принадлежности циклу событий
    #--------------------------------------------------------------------------------------------------------------
    def _check_loop(
        self,
        ) -> None:

        """
        Reject calls from a different event loop.
        """

        if self._loop is not None and self._loop is not asyncio.get_running_loop():
            raise RuntimeError("gateway must be used in its owning loop")
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Подготовка прямых каналов
    #--------------------------------------------------------------------------------------------------------------
    async def _open_channels(
        self,
        ) -> None:

        """
        Open each owned direct channel under diagnostic recursion protection.
        """

        context = delivery_context.set(True)
        try:
            for destination in self._config.destinations:
                channel = destination.channel_factory()
                if any(channel is previous for previous in self._channels.values()):
                    raise ValueError("gateway factories must create separate channels")
                self._channels[destination.destination_id] = channel
                await channel.open()
        finally:
            delivery_context.reset(context)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Отказ от неподдерживаемого Expect до чтения тела
    #--------------------------------------------------------------------------------------------------------------
    async def _expect(
        self,
        request: web.Request,
        ) -> web.StreamResponse:

        """
        Reject Expect before reading a body or acknowledging an unauthenticated request.

        :param request: Incoming HTTP request.
        :type request: web.Request

        :return: Early rejection or continuation response for the Expect header.
        :rtype: web.StreamResponse
        """

        # request - входящий HTTP-запрос.

        return self._reject(417, "gateway_expect_unsupported")
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Безопасный отказ с закрытием соединения
    #--------------------------------------------------------------------------------------------------------------
    def _reject(
        self,
        status: int,
        reason: str,
        retry_after: float = 1.0,
        ) -> web.Response:

        """
        Return a fixed safe error and close rather than drain an untrusted body.

        :param status: Fixed HTTP status.
        :type status: int

        :param reason: Safe fixed machine-readable reason.
        :type reason: str

        :param retry_after: Minimum delay before another attempt, in seconds.
        :type retry_after: float

        :return: Bounded HTTP response containing only the fixed failure code.
        :rtype: web.Response
        """

        # status - заданный числовой HTTP-статус.
        # reason - безопасный фиксированный код причины.
        # retry_after - нижняя граница повторной попытки, секунды.

        from aiohttp import web

        response = web.json_response({"reason": reason}, status=status,
            headers={"Retry-After": str(math.ceil(retry_after))} if status == 429 else None)
        response.force_close()
        return response
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Проверка отдельного сервисного токена
    #--------------------------------------------------------------------------------------------------------------
    def _authenticate(
        self,
        request: web.Request,
        ) -> NotificationGatewayPrincipal | None:

        """
        Compare bounded bearer hashes without accepting alternate credential locations.

        :param request: Incoming HTTP request.
        :type request: web.Request

        :return: Matching configured application policy, or None on authentication failure.
        :rtype: NotificationGatewayPrincipal | None
        """

        # request - входящий HTTP-запрос.

        headers = request.headers.getall("Authorization", [])
        if len(headers) != 1 or re.fullmatch(r"Bearer [A-Za-z0-9_-]{32,512}", headers[0]) is None:
            return None

        digest = hashlib.sha256(headers[0][7:].encode("ascii")).digest()
        match = None
        for expected, principal in self._tokens:
            if hmac.compare_digest(digest, expected):
                match = principal

        return match
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Готовность исходящего канала без попытки доставки
    #--------------------------------------------------------------------------------------------------------------
    def _probe_status(
        self,
        identity: Identity,
        ) -> dict[str, object]:

        """
        Observe lifecycle only, without consuming delivery capacity or provider rate limits.

        :param identity: Already authorized identity, never returned in the response.
        :type identity: Identity

        :return: Cached lifecycle readiness.
        :rtype: dict[str, object]
        """

        # identity — проверена общим endpoint; наблюдение не меняет счётчики доставки.

        return {"ready": self._state == "running", "reason": None if self._state == "running" else "closed"}
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Проверка доступа и приём ограниченного запроса
    #--------------------------------------------------------------------------------------------------------------
    async def _handle(
        self,
        request: web.Request,
        ) -> web.Response:

        """
        Authenticate and reserve capacity before bounded body reading and dispatch.

        :param request: Incoming HTTP request.
        :type request: web.Request

        :return: Bounded gateway response after authentication and request validation.
        :rtype: web.Response
        """

        # request - входящий HTTP-запрос.

        self._counts["requests"] += 1
        if self._state != "running":
            return self._reject(503, "gateway_closing")

        principal = self._authenticate(request)
        if principal is None:
            self._counts["auth_denied"] += 1
            return self._reject(401, "gateway_auth_denied")

        if (len(self._active) >= self._config.capacity or
                self._principal_active[principal.name] >= principal.capacity):
            self._counts["overloaded"] += 1
            return self._reject(429, "gateway_overloaded")

        now = asyncio.get_running_loop().time()
        delay = self._principal_next.get(principal.name, 0) - now
        if delay > 0:
            self._counts["rate_limited"] += 1
            # При одинаковом тике часов вычитание float может дать interval + epsilon.
            # Ограничиваем только HTTP-подсказку; точный deadline допуска не меняется.
            return self._reject(429, "gateway_principal_rate", min(delay, principal.min_interval))

        self._principal_next[principal.name] = now + principal.min_interval

        # Сжатие запрещено до чтения; parser не распаковывает тело автоматически.
        if request.query_string or request.headers.get("Content-Encoding", "identity") != "identity":
            return self._reject(400, "gateway_invalid_request")

        if request.content_type != "application/json":
            return self._reject(415, "gateway_content_type")

        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            return self._reject(413, "gateway_request_too_large")

        task = asyncio.current_task()
        assert task is not None
        self._active.add(task)
        self._principal_active[principal.name] += 1
        started = asyncio.get_running_loop().time()
        context = delivery_context.set(True)
        try:
            # Отдельный timeout защищает от медленного тела. Для chunked действует тот же предел байтов.
            data = await asyncio.wait_for(self._read_body(request), self._config.body_timeout)
            if data is None:
                self._counts["invalid"] += 1
                return self._reject(413, "gateway_request_too_large")
            envelope = NotificationGatewayRequest.from_bytes(data)
            if (envelope.delivery.notification.identity != principal.identity or
                    envelope.alias not in principal.aliases):
                self._counts["auth_denied"] += 1
                return self._reject(403, "gateway_auth_denied")
            return await self._dispatch(envelope, started)
        except asyncio.CancelledError:
            self._counts["cancelled_requests"] += 1
            raise
        except asyncio.TimeoutError:
            self._counts["body_timeout"] += 1
            return self._reject(408, "gateway_body_timeout")
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            self._counts["invalid"] += 1
            return self._reject(400, "gateway_invalid_request")
        except Exception:
            self._counts["request_errors"] += 1
            return self._reject(500, "gateway_request_failed")
        finally:
            self._active.discard(task)
            self._principal_active[principal.name] -= 1
            delivery_context.reset(context)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Чтение тела с ограничением размера
    #--------------------------------------------------------------------------------------------------------------
    async def _read_body(
        self,
        request: web.Request,
        ) -> bytes | None:

        """
        Read at most the wire limit plus one small chunk without decompression.

        :param request: Incoming HTTP request.
        :type request: web.Request

        :return: Bounded request bytes, or None after recording a read rejection.
        :rtype: bytes | None
        """

        # request - входящий HTTP-запрос.

        data = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            if len(data) + len(chunk) > MAX_REQUEST_BYTES:
                return None
            data.extend(chunk)

        return bytes(data)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Одна попытка с проверкой alias и сроков
    #--------------------------------------------------------------------------------------------------------------
    async def _dispatch(
        self,
        envelope: NotificationGatewayRequest,
        started: float,
        ) -> web.Response:

        """
        Authorize one direct attempt with server, expiry and elapsed-time budgets.

        :param envelope: Validated gateway request.
        :type envelope: NotificationGatewayRequest

        :param started: Monotonic request admission time.
        :type started: float

        :return: Correlated HTTP response describing the single provider attempt.
        :rtype: web.Response
        """

        # envelope - проверенный запрос одной попытки.
        # started - монотонное время приёма запроса.

        from aiohttp import web

        alias = envelope.alias
        if alias in self._busy:
            self._counts["overloaded"] += 1
            return self._reject(429, "gateway_destination_busy")

        delay = self._destination_next.get(alias, 0) - asyncio.get_running_loop().time()
        if delay > 0:
            self._counts["rate_limited"] += 1
            return self._reject(429, "gateway_destination_rate", min(delay, self._config.destination_interval))

        destination = next(item for item in self._config.destinations if item.destination_id == alias)
        now = self._utc_now()
        event = envelope.delivery.notification
        elapsed = asyncio.get_running_loop().time() - started

        # Часы разных VM могут расходиться. Явный допуск ослабляет только сравнение
        # UTC отправителя с UTC сервера; исходные даты в уведомлении не меняются.
        # Это не измерение смещения: в пределах допуска сервер не отличает старое
        # сообщение от свежего сообщения с отстающей машины.
        skew = self._config.clock_skew_tolerance
        remaining = min(envelope.timeout - elapsed, envelope.remaining_ttl - elapsed,
            (event.expires_at - now).total_seconds() + skew,
            destination.retry.ttl - (now - event.created_at).total_seconds() + skew,
            self._config.attempt_timeout, destination.retry.attempt_timeout, destination.retry.ttl)

        # Относительные бюджеты клиента и монотонное время обработки не получают
        # прибавку допуска. Даже при неверных UTC-часах попытка остаётся ограниченной.
        # Старый future_tolerance сохраняет только одностороннее действие; допуски
        # не складываются, чтобы настройка двух полей не расширяла окно неожиданно.
        future_limit = max(self._config.future_tolerance, skew)
        if remaining <= 0:
            self._counts["expired"] += 1
            result = DeliveryResult(status=DeliveryStatus.PERMANENT_FAILURE, reason_code="gateway_expired")
        elif (event.created_at - now).total_seconds() > future_limit:
            self._counts["clock_skew"] += 1
            result = DeliveryResult(status=DeliveryStatus.PERMANENT_FAILURE, reason_code="gateway_clock_skew")
        else:
            # В одном alias работает только один канал. Очереди ожидания и второго retry loop нет.
            self._busy.add(alias)
            self._destination_next[alias] = asyncio.get_running_loop().time() + self._config.destination_interval
            self._counts["attempts"] += 1
            try:
                delivery = replace(envelope.delivery, remaining_timeout=remaining)
                result = await asyncio.wait_for(self._channels[alias].send(delivery), remaining)
                if not isinstance(result, DeliveryResult) or result.source is not ResultSource.PROVIDER:
                    raise TypeError("gateway requires a provider result")
            except asyncio.CancelledError:
                self._counts["unknown"] += 1
                raise
            except Exception:
                # Provider мог успеть принять сообщение до timeout/ошибки. Повтор решает клиент.
                result = DeliveryResult(status=DeliveryStatus.UNKNOWN, reason_code="gateway_attempt_unknown")
            finally:
                self._busy.remove(alias)
            self._counts[result.status.value] += 1

        body = encode_response(envelope.delivery, result, schema_version=envelope.schema_version)
        response = web.Response(body=body, content_type="application/json")
        response.force_close()
        return response
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Завершение запросов и каналов в пределах общего срока
    #--------------------------------------------------------------------------------------------------------------
    async def _shutdown(
        self,
        ) -> None:

        """
        Drain requests, cancel the remainder and close providers within one shared deadline.
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._config.shutdown_timeout
        context = delivery_context.set(True)
        try:
            if self._site is not None:
                await self._site.stop()
            # Часть общего срока оставляем на отмену и закрытие всех клиентов, а не только первого.
            if self._active:
                _, pending = await asyncio.wait(tuple(self._active), timeout=max(0, deadline - loop.time()) * 0.6)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.wait(pending, timeout=max(0, deadline - loop.time()) * 0.25)
            tasks = [asyncio.create_task(self._close_channel(channel)) for channel in self._channels.values()]
            if self._runner is not None:
                tasks.append(asyncio.create_task(self._runner.cleanup()))
            if tasks:
                done, pending = await asyncio.wait(tasks, timeout=max(0, deadline - loop.time()))
                for task in pending:
                    task.cancel()
                for task in done:
                    if not task.cancelled() and task.exception() is not None:
                        self._counts["close_failed"] += 1
                if pending:
                    self._counts["close_failed"] += len(pending)
                    # Завершение отмены обеспечивается контрактом адаптера; исключения забирает callback.
                    for task in pending:
                        task.add_done_callback(_consume_task)
        finally:
            self._tokens.clear()
            self._state = "closed"
            delivery_context.reset(context)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Закрытие одного канала без раскрытия ошибки
    #--------------------------------------------------------------------------------------------------------------
    async def _close_channel(
        self,
        channel: NotificationChannel,
        ) -> None:

        """
        Close one channel without exposing transport exception details.

        :param channel: Owned provider channel.
        :type channel: NotificationChannel
        """

        # channel - канал, принадлежащий серверу.

        try:
            await channel.close()
        except Exception:
            self._counts["close_failed"] += 1
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Чтение результата поздней очистки
#------------------------------------------------------------------------------------------------------------------
def _consume_task(
    task: asyncio.Task[object],
    ) -> None:

    """
    Retrieve a late cleanup exception without logging provider data.

    :param task: Tracked asynchronous operation.
    :type task: asyncio.Task[object]
    """

    # task - учтённая асинхронная операция.

    if not task.cancelled():
        task.exception()
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Работа отдельного процесса до сигнала остановки
#------------------------------------------------------------------------------------------------------------------
async def _serve(
    config: NotificationGatewayServerConfig,
    host: str,
    port: int,
    context: ssl.SSLContext | None,
    stop_file: Path | None = None,
    ) -> None:

    """
    Run the configured gateway until the process is interrupted.

    :param config: Validated server configuration.
    :type config: NotificationGatewayServerConfig

    :param host: Explicit bind address.
    :type host: str

    :param port: Listening port; zero asks the OS to select a free port.
    :type port: int

    :param context: Server TLS context or None for loopback HTTP.
    :type context: ssl.SSLContext | None

    :param stop_file: Optional local stop request file, initially absent.
    :type stop_file: Path | None
    """

    # config - проверенные настройки сервера.
    # host - явный адрес прослушивания.
    # port - TCP-порт; ноль выбирает свободный порт.
    # context - настройки шифрования серверного соединения.
    # stop_file - локальный файл запроса остановки; содержимое не читается.

    gateway = NotificationGateway(config)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signal_installed = False
    try:
        if stop_file is not None and stop_file.exists():
            raise ValueError("stop file must be absent at startup")
        # На Unix служебный SIGTERM запускает ту же очистку, что Ctrl+C. Windows использует Ctrl+C.
        try:
            loop.add_signal_handler(signal.SIGTERM, stop.set)
            signal_installed = True
        except NotImplementedError:
            pass
        await gateway.start(host=host, port=port, ssl_context=context)
        print(f"NotificationGateway запущен, TCP-порт {gateway.port}. Для остановки нажмите Ctrl+C.", flush=True)
        # Одна ограниченная проверка в секунду позволяет корректно остановить Windows-задачу
        # без публичного admin endpoint и без принудительного уничтожения процесса.
        while not stop.is_set():
            if stop_file is not None and stop_file.exists():
                break
            try:
                await asyncio.wait_for(stop.wait(), 1)
            except asyncio.TimeoutError:
                pass
    finally:
        try:
            await gateway.close()
        finally:
            if signal_installed:
                loop.remove_signal_handler(signal.SIGTERM)
            # Только агрегаты: ни principals/alias, ни тексты/адреса, ни токены не выводятся.
            print(json.dumps({"kind": "gateway_summary", "stats": gateway.stats()}, sort_keys=True), flush=True)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Запуск gateway с JSON или доверенной Python-фабрикой
#------------------------------------------------------------------------------------------------------------------
def main(
    argv: Sequence[str] | None = None,
    ) -> int:

    """
    Load local JSON or a trusted Python factory and run a separate gateway process.

    :param argv: Explicit CLI arguments or None.
    :type argv: Sequence[str] | None

    :return: Zero on success, otherwise a documented nonzero process exit code.
    :rtype: int
    """

    # argv - аргументы запуска; None читает командную строку процесса.

    parser = _GatewayParser(description="Исходящий gateway Remote Watch без контура команд.")
    parser.add_argument("factory", nargs="?", help="Доверенная локальная функция module:function")
    parser.add_argument("--config", help="JSON-файл настроек gateway, схема версии 1")
    parser.add_argument("--check-config", action="store_true",
                        help="Проверить настройки без запуска gateway и чтения токенов")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--stop-file", type=Path, help="Локальный файл для запроса штатной остановки")
    args = parser.parse_args(argv)
    if (args.factory is None) == (args.config is None):
        parser.error("Укажите либо --config, либо Python-фабрику module:function.")

    stage = "configuration"
    try:
        # JSON предназначен для обычного развёртывания без собственного Python-кода.
        # Фабрика остаётся альтернативой для пользовательских адаптеров и выполняется
        # как доверенный код, в том числе при --check-config.
        if args.config is not None:
            from remote_watch.gateway.notification_json_config import load_notification_gateway_config

            config = load_notification_gateway_config(args.config)
        else:
            module, name = args.factory.split(":")
            if not name.isidentifier():
                raise ValueError("invalid factory")
            config = getattr(importlib.import_module(module), name)()
        if not isinstance(config, NotificationGatewayServerConfig):
            raise TypeError("factory must return NotificationGatewayServerConfig")
        stage = "tls"
        if bool(args.cert) != bool(args.key):
            raise ValueError("both certificate and key are required")
        if args.check_config:
            print("Настройки gateway корректны. Значения переменных окружения, сертификаты и сеть не проверялись.")
            return 0
        context = None
        if args.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(args.cert, args.key)
        stage = "startup"
        # Старый вызов без stop_file сохраняется для встраивания и существующих фабрик.
        if args.stop_file is None:
            asyncio.run(_serve(config, args.host, args.port, context))
        else:
            asyncio.run(_serve(config, args.host, args.port, context, args.stop_file))
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        from remote_watch.gateway.notification_json_config import NotificationGatewayConfigError

        # Выбираем только заранее известные категории. Не печатаем str(error), traceback
        # или аргументы пользователя: в них могут оказаться токены и частные адреса.
        if isinstance(error, NotificationGatewayConfigError):
            code, field = error.code, error.field
        elif isinstance(error, NotificationGatewayStartupError):
            code, field = "startup_failed", error.stage
        elif isinstance(error, ImportError):
            code, field = "dependency_missing", stage
        else:
            code, field = "operation_failed", stage
        hint = error.hint if isinstance(error, NotificationGatewayConfigError) else None
        print(f"Ошибка gateway: code={code} field={field}. {hint or 'Значения и детали скрыты.'}", flush=True)
        return 1

    return 0
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль remote_watch.gateway.notification_server не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
