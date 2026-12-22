# Одна попытка доставки через HTTPS-шлюз без передачи клиенту токенов мессенджера.
#
# Version 1.1.1
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> NotificationGatewayClientConfig: Настройки адреса gateway и разрешённого назначения
#    Интерфейс:
#    -> destination(): Ленивое назначение с заданным способом доставки
#    Специальные методы:
#    -> __post_init__(): Проверка настроек и ограничений
#    Служебные методы:
#    -> _check_policy(): Проверка резерва времени на сетевой обмен
#
# -> NotificationGatewayChannel: Доставка через шлюз без токенов мессенджера на клиенте
#    Конструктор:
#    -> __init__(): Настройки доставки до открытия HTTP-клиента
#    Интерфейс:
#    -> open(): Открытие канала в принадлежащем ему цикле событий
#    -> send(): Одна попытка отправки без собственного цикла повторов
#    -> close(): Закрытие канала и освобождение временных данных


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import ssl
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial

from remote_watch._credentials import resolve_token, validate_credentials
from remote_watch._validation import require_number
from remote_watch.adapters._common import (
    http_failure,
    retry_after,
    validate_endpoint,
)
from remote_watch.adapters._http import HttpSender
from remote_watch.config import DeliveryMode, Destination, RetryPolicy
from remote_watch.notifications.delivery import (
    Delivery,
    DeliveryResult,
    DeliveryStatus,
    ResultSource,
)
from remote_watch.notifications.display import validate_display
from remote_watch.notifications.gateway_protocol import (
    MAX_RESPONSE_BYTES,
    NotificationGatewayRequest,
    _decode,
    decode_response,
    encode_json,
    validate_alias,
)

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Настройки адреса gateway и разрешённого назначения
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class NotificationGatewayClientConfig:
    """
    Bind a destination to a fixed gateway endpoint and one authorized alias.

    :param endpoint: Provider or gateway base endpoint without credentials.
    :type endpoint: str

    :param alias: Configured destination name authorized by the gateway principal.
    :type alias: str

    :param token_env: Environment variable name used instead of a literal credential.
    :type token_env: str | None

    :param token: Private literal credential excluded from representations.
    :type token: str | None

    :param server_timeout: Maximum gateway processing duration, in seconds.
    :type server_timeout: float

    :param network_margin: Additional network allowance around the gateway timeout, in seconds.
    :type network_margin: float

    :param allow_http: Explicit opt-in to unencrypted HTTP for supported local tests.
    :type allow_http: bool

    :param schema_version: Serialized schema version, or automatic selection where explicitly supported.
    :type schema_version: int | None

    :param ssl_context: Explicit verifying TLS context, or None for default trust.
    :type ssl_context: ssl.SSLContext | None

    :param display_mode: Full, compact or text presentation; None inherits gateway settings where supported.
    :type display_mode: str | None

    :param display_fields: Selected presentation field groups, or None for mode defaults.
    :type display_fields: tuple[str, ...] | None
    """

    endpoint: str                       # Базовый HTTPS-адрес gateway, без токена и query.
    alias: str                          # Имя получателя в конфигурации gateway.
    token_env: str | None = field(default=None, repr=False)  # Имя переменной; альтернатива token.
    token: str | None = field(default=None, repr=False)  # Сервисный токен из приватных настроек.
    server_timeout: float = 8.0         # Верхний срок обработки запроса gateway, секунды.
    network_margin: float = 1.0         # Резерв на обмен с gateway, секунды.
    allow_http: bool = False            # Явное разрешение HTTP только для локальной проверки.
    schema_version: int | None = None   # None — выбор 1 либо 3 при заданном display_mode.
    ssl_context: ssl.SSLContext | None = field(default=None, repr=False, compare=False)  # Явное доверие CA.
    display_mode: str | None = None     # full/compact/text; None — оставить серверный режим.
    display_fields: tuple[str, ...] | None = None  # Группы полей; None — состав выбранного режима.

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Ленивое назначение с заданным способом доставки
    #--------------------------------------------------------------------------------------------------------------
    def destination(
        self,
        destination_id: str,
        *,
        retry: RetryPolicy | None = None,
        outstanding_capacity: int = 256,
        ) -> Destination:

        """
        Create a gateway-mode destination whose retries remain owned by the application runtime.

        :param destination_id: Logical routing identifier.
        :type destination_id: str

        :param retry: Shared runtime and channel policy.
        :type retry: RetryPolicy | None

        :param outstanding_capacity: Maximum queued, active and retrying deliveries.
        :type outstanding_capacity: int

        :return: Lazy destination configuration.
        :rtype: Destination
        """

        # destination_id - логическое имя получателя для маршрутизации.
        # retry - общие ограничения runtime и канала.
        # outstanding_capacity - предел незавершённых доставок.

        policy = retry if retry is not None else RetryPolicy()
        self._check_policy(policy)
        return Destination(destination_id=destination_id, mode=DeliveryMode.GATEWAY, provider="gateway",
                           channel_factory=partial(NotificationGatewayChannel, self, retry=policy),
                           retry=policy, outstanding_capacity=outstanding_capacity)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка настроек и ограничений
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Validate fixed routing and finite budgets without reading credentials.
        """

        validate_endpoint(self.endpoint, self.allow_http)
        validate_alias(self.alias)
        validate_credentials(self.token, self.token_env, "gateway")
        if self.ssl_context is not None and (not isinstance(self.ssl_context, ssl.SSLContext)
                or self.ssl_context.verify_mode != ssl.CERT_REQUIRED or not self.ssl_context.check_hostname):
            raise ValueError("gateway TLS context must verify certificates and hostnames")

        require_number(self.server_timeout, "server_timeout")
        require_number(self.network_margin, "network_margin")
        if self.display_mode is None:
            if self.display_fields is not None:
                raise ValueError("display fields require a display mode")
        else:
            object.__setattr__(self, "display_fields", validate_display(self.display_mode, self.display_fields))

        # Существующий клиент без override по-прежнему посылает схему 1.
        # Режим требует схемы 3; явно указанную старую схему не подменяем молча.
        if self.schema_version is None:
            object.__setattr__(self, "schema_version", 3 if self.display_mode is not None else 1)

        if type(self.schema_version) is not int or self.schema_version not in (1, 2, 3):
            raise ValueError("unsupported gateway schema version")

        if self.display_mode is not None and self.schema_version != 3:
            raise ValueError("client display requires gateway schema 3")
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СЛУЖЕБНЫЙ МЕТОД : Проверка резерва времени на сетевой обмен
    #--------------------------------------------------------------------------------------------------------------
    def _check_policy(
        self,
        policy: RetryPolicy,
        ) -> None:

        """
        Require room for a gateway result within the client's attempt deadline.

        :param policy: Timeout and retry policy.
        :type policy: RetryPolicy
        """

        # policy - политика времени ожидания и повторов.

        if not isinstance(policy, RetryPolicy):
            raise TypeError("retry must be RetryPolicy")

        if self.server_timeout + self.network_margin > policy.attempt_timeout:
            raise ValueError("gateway server timeout and network margin exceed attempt_timeout")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Доставка через шлюз без токенов мессенджера на клиенте
#------------------------------------------------------------------------------------------------------------------
class NotificationGatewayChannel:
    """
    Send one correlated request; it does not import a concrete provider or retry internally.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        config: NotificationGatewayClientConfig,
        *,
        retry: RetryPolicy | None = None,
        ) -> None:

        """
        Prepare lazy HTTP ownership without accessing the network or credentials.

        :param config: Validated settings.
        :type config: NotificationGatewayClientConfig

        :param retry: Shared runtime and channel policy.
        :type retry: RetryPolicy | None
        """

        # config - проверенные настройки выбранного сценария.
        # retry - общие ограничения runtime и канала.

        if not isinstance(config, NotificationGatewayClientConfig):
            raise TypeError("config must be NotificationGatewayClientConfig")

        self._policy = retry if retry is not None else RetryPolicy()
        config._check_policy(self._policy)
        self._config = config
        self._http = HttpSender(self._policy, response_limit=MAX_RESPONSE_BYTES,
                                json_encoder=encode_json,
                                json_decoder=partial(_decode, limit=MAX_RESPONSE_BYTES),
                                ssl_context=config.ssl_context)
        self._token: str | None = None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Открытие канала в принадлежащем ему цикле событий
    #--------------------------------------------------------------------------------------------------------------
    async def open(
        self,
        ) -> None:

        """
        Resolve a service credential and open the client in the worker loop.
        """

        if self._token is not None:
            await self._http.open()
            return

        token = resolve_token(self._config.token, self._config.token_env, "gateway")

        await self._http.open()
        self._token = token
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Одна попытка отправки без собственного цикла повторов
    #--------------------------------------------------------------------------------------------------------------
    async def send(
        self,
        delivery: Delivery,
        ) -> DeliveryResult:

        """
        Perform one request with conservative expiry and correlated result validation.

        :param delivery: Immutable delivery attempt.
        :type delivery: Delivery

        :return: Sanitized provider result.
        :rtype: DeliveryResult
        """

        # delivery - подготовленные данные одной попытки.

        if self._token is None:
            raise RuntimeError("channel is not open")

        if not isinstance(delivery, Delivery):
            raise TypeError("delivery must be Delivery")

        # Runtime передаёт остаток монотонного срока попытки с учётом TTL и остановки.
        # UTC может только дополнительно сократить этот срок, но не продлить его.
        utc_remaining = (delivery.notification.expires_at - datetime.now(timezone.utc)).total_seconds()
        remaining = min(utc_remaining, self._policy.ttl, self._policy.attempt_timeout,
                        delivery.remaining_timeout if delivery.remaining_timeout is not None else float("inf"))
        timeout = min(self._config.server_timeout, remaining - self._config.network_margin)
        if timeout <= 0:
            return DeliveryResult(source=ResultSource.GATEWAY, status=DeliveryStatus.PERMANENT_FAILURE,
                                  reason_code="gateway_budget_exhausted")

        try:
            # Копия относится только к этому получателю: другие каналы того же
            # события и общая immutable Notification не получают чужой режим.
            if self._config.display_mode is not None:
                delivery = replace(delivery, display_mode=self._config.display_mode,
                                   display_fields=self._config.display_fields)
            request = NotificationGatewayRequest(delivery=delivery, alias=self._config.alias,
                                   remaining_ttl=remaining, timeout=timeout,
                                   schema_version=self._config.schema_version)
        except (ValueError, TypeError, OverflowError):
            # Неверный для wire размер не является неизвестным исходом: сеть ещё не начата.
            return DeliveryResult(source=ResultSource.GATEWAY, status=DeliveryStatus.PERMANENT_FAILURE,
                                  reason_code="gateway_payload_limits")

        response = await self._http.post(self._config.endpoint.rstrip("/") + "/v1/notifications",
                                         request.to_dict(), self._token)
        if isinstance(response, DeliveryResult):
            return replace(response, source=ResultSource.GATEWAY)

        status, headers, body = response
        if not 200 <= status <= 299:
            result = http_failure(status, retry_after(headers["retry-after"]))
            # Ошибку доступа к gateway не выдаём за отказ сервиса Telegram/ntfy.
            if status in (401, 403):
                result = replace(result, reason_code="gateway_auth_denied")
            return replace(result, source=ResultSource.GATEWAY)

        try:
            return decode_response(body, delivery, schema_version=self._config.schema_version)
        except (ValueError, TypeError, OverflowError):
            return DeliveryResult(source=ResultSource.GATEWAY, status=DeliveryStatus.UNKNOWN,
                                  reason_code="invalid_gateway_response")
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Закрытие канала и освобождение временных данных
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Close the client and discard the cached service token.
        """

        try:
            await self._http.close()
        finally:
            self._token = None
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print(
        "Модуль remote_watch.adapters.notification_gateway не предназначен для прямого запуска.",
    )
#------------------------------------------------------------------------------------------------------------------
