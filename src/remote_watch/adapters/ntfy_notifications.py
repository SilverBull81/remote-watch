# Исходящие уведомления через JSON publish API сервера ntfy.
#
# Version 1.1.3
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> NtfyConfig: Настройки получателя ntfy
#    Интерфейс:
#    -> destination(): Создание получателя с общей политикой таймаутов
#    Специальные методы:
#    -> __post_init__(): Проверка настроек до начала сетевой работы
#
# -> NtfyChannel: Публикация уведомления в ntfy
#    Конструктор:
#    -> __init__(): Настройки публикации до открытия канала
#    Интерфейс:
#    -> open(): Подготовка клиента и данных авторизации
#    -> send(): Одна попытка отправки и проверка ответа
#    -> close(): Закрытие клиента и освобождение ресурсов
#
# Служебные функции:
# -> _encode_json(): Компактный JSON с кириллицей в UTF-8
# -> _publish_payload(): Ограничение текста и полного запроса перед отправкой


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from functools import partial

from remote_watch._credentials import resolve_token, validate_credentials
from remote_watch._validation import require_int, require_text, text_tuple
from remote_watch.adapters._common import (
    http_failure,
    render,
    retry_after,
    truncate,
    validate_endpoint,
)
from remote_watch.adapters._http import HttpSender
from remote_watch.config import Destination, RetryPolicy
from remote_watch.notifications.delivery import Delivery, DeliveryResult, DeliveryStatus
from remote_watch.notifications.display import validate_display

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Настройки получателя ntfy
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class NtfyConfig:
    """
    Configure a fixed ntfy topic with explicit authenticated or anonymous access.

    :param topic: Notification topic or routing topic selector.
    :type topic: str

    :param token_env: Environment variable name used instead of a literal credential.
    :type token_env: str | None

    :param token: Private literal credential excluded from representations.
    :type token: str | None

    :param endpoint: Provider or gateway base endpoint without credentials.
    :type endpoint: str

    :param title: Notification title shown by the provider.
    :type title: str

    :param priority: Provider notification priority.
    :type priority: int

    :param tags: Explicit notification tags used for routing or provider presentation.
    :type tags: tuple[str, ...]

    :param allow_http: Explicit opt-in to unencrypted HTTP for supported local tests.
    :type allow_http: bool

    :param display_mode: Full, compact or text presentation for this ntfy destination.
    :type display_mode: str

    :param display_fields: Selected presentation field groups, or None for mode defaults.
    :type display_fields: tuple[str, ...] | None
    """

    topic: str = field(repr=False)              # Тема на сервере ntfy; не тема маршрутизации.
    token_env: str | None = field(default=None, repr=False)  # Имя переменной; оба None — без авторизации.
    token: str | None = field(default=None, repr=False)  # Bearer-токен непосредственно в настройках.
    endpoint: str = "https://ntfy.sh"           # Корень выбранного сервера ntfy.
    title: str = "Remote Watch"                 # Заголовок уведомления на телефоне.
    priority: int = 3                           # Приоритет ntfy от 1 до 5.
    tags: tuple[str, ...] = ()                  # Метки отображения ntfy, отдельно от routing tags.
    allow_http: bool = False                    # Явное разрешение HTTP для своего сервера.
    display_mode: str = "full"                  # Полная шапка, компактный источник либо только текст.
    display_fields: tuple[str, ...] | None = None  # Группы полей; None — состав выбранного режима.

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Создание получателя с общей политикой таймаутов
    #--------------------------------------------------------------------------------------------------------------
    def destination(
        self,
        destination_id: str,
        *,
        retry: RetryPolicy | None = None,
        outstanding_capacity: int = 256,
        ) -> Destination:

        """
        Create a destination whose channel and runtime share one timeout policy.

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
        return Destination(
            destination_id=destination_id, provider="ntfy", retry=policy,
            outstanding_capacity=outstanding_capacity,
            channel_factory=partial(NtfyChannel, self, retry=policy),
        )
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка настроек до начала сетевой работы
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Validate a fixed topic and bounded display settings without side effects.
        """

        validate_endpoint(self.endpoint, self.allow_http)
        validate_credentials(self.token, self.token_env, "ntfy")
        object.__setattr__(self, "display_fields", validate_display(self.display_mode, self.display_fields))

        # Тема фиксирована для получателя. Значение из LogRecord не может перенаправить публикацию.
        if not isinstance(self.topic, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.topic) is None:
            raise ValueError("topic must contain 1..64 ASCII letters, digits, underscores or hyphens")

        require_text(self.title, "title", 256)
        require_int(self.priority, "priority")
        if self.priority > 5:
            raise ValueError("priority must be between one and five")

        # Копия набора меток защищает конфигурацию от последующего изменения исходного списка.
        object.__setattr__(self, "tags", text_tuple(self.tags, "tags"))
        if len(self.tags) > 16:
            raise ValueError("at most sixteen tags are supported")

        # Даже метаданные с экранированием должны оставлять место для отметки об усечении.
        # Проверяем это при настройке, чтобы неверный набор меток не ломал каждую отправку.
        _publish_payload(self, "\n[truncated]")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Публикация уведомления в ntfy
#------------------------------------------------------------------------------------------------------------------
class NtfyChannel:
    """
    Publish one bounded JSON message per call without hidden retries.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        config: NtfyConfig,
        *,
        retry: RetryPolicy | None = None,
        ) -> None:

        """
        Keep settings locally until the channel is opened by the runtime.

        :param config: Validated provider configuration.
        :type config: NtfyConfig

        :param retry: Shared runtime and channel policy.
        :type retry: RetryPolicy | None
        """

        # config - проверенные настройки сервиса.
        # retry - общие ограничения runtime и канала.

        if not isinstance(config, NtfyConfig):
            raise TypeError("config must be NtfyConfig")

        self._config = config
        self._http = HttpSender(retry if retry is not None else RetryPolicy(), json_encoder=_encode_json)
        self._token: str | None = None
        self._opened = False
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Подготовка клиента и данных авторизации
    #--------------------------------------------------------------------------------------------------------------
    async def open(
        self,
        ) -> None:

        """
        Resolve optional authentication and open an owned client in the worker loop.
        """

        if self._opened:
            await self._http.open()
            return

        token = resolve_token(self._config.token, self._config.token_env, "ntfy")
        await self._http.open()
        self._token = token
        self._opened = True
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Одна попытка отправки и проверка ответа
    #--------------------------------------------------------------------------------------------------------------
    async def send(
        self,
        delivery: Delivery,
        ) -> DeliveryResult:

        """
        Publish a fixed-topic JSON message and validate the acknowledgement.

        :param delivery: Immutable delivery attempt.
        :type delivery: Delivery

        :return: Sanitized provider result.
        :rtype: DeliveryResult
        """

        # delivery - подготовленные данные одной попытки.

        if not self._opened:
            raise RuntimeError("channel is not open")

        if not isinstance(delivery, Delivery):
            raise TypeError("delivery must be Delivery")

        # Проверяем не только текст, но и байты JSON, которые действительно отправит HTTP-клиент.
        text = render(delivery, self._config.display_mode, self._config.display_fields)
        payload = _publish_payload(self._config, text)
        sizes = {"message_bytes": len(str(payload["message"]).encode("utf-8")),
                 "request_bytes": len(_encode_json(payload).encode("utf-8"))}
        response = await self._http.post(self._config.endpoint.rstrip('/') + '/', payload, self._token)
        if isinstance(response, DeliveryResult):
            return replace(response, **sizes)

        status, headers, body = response
        if not 200 <= status <= 299:
            # Копируем лишь ограниченный числовой code. error/link и прочие поля
            # ответа могут содержать приватные данные и не выходят из адаптера.
            code = body.get("code") if isinstance(body, dict) else None
            code = code if type(code) is int and 0 <= code <= 999999 else None
            return replace(http_failure(status, retry_after(headers["retry-after"])),
                           provider_code=code, http_status=status, **sizes)

        if isinstance(body, dict) and body.get("event") == "message" and body.get("topic") == self._config.topic:
            message_id = body.get("id")
            if isinstance(message_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", message_id):
                return DeliveryResult(status=DeliveryStatus.PROVIDER_ACCEPTED, provider_message_id=message_id,
                                      http_status=status, **sizes)

        return DeliveryResult(status=DeliveryStatus.UNKNOWN, reason_code="invalid_response",
                              http_status=status, **sizes)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Закрытие клиента и освобождение ресурсов
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Close the owned client and clear authentication even if cleanup is cancelled.
        """

        try:
            await self._http.close()
        finally:
            self._token = None
            self._opened = False
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Компактный JSON с кириллицей в UTF-8
#------------------------------------------------------------------------------------------------------------------
def _encode_json(
    payload: object,
    ) -> str:

    """
    Serialize JSON without expanding Unicode characters into ASCII escapes.

    :param payload: JSON-compatible request data.
    :type payload: object

    :return: The exact JSON text used by the HTTP client.
    :rtype: str
    """

    # payload - данные запроса; содержимое не выводится в диагностику.

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Ограничение текста и полного запроса перед отправкой
#------------------------------------------------------------------------------------------------------------------
def _publish_payload(
    config: NtfyConfig,
    message: str,
    ) -> dict[str, object]:

    """
    Bound message bytes and serialized JSON bytes independently.

    :param config: Validated destination metadata.
    :type config: NtfyConfig

    :param message: Rendered notification text.
    :type message: str

    :return: One publish request within both default ntfy limits.
    :rtype: dict[str, object]
    """

    # config - постоянные настройки получателя.
    # message - текст со сведениями об источнике и идентификаторами доставки.

    # Документированный предел ntfy — 4096 байт, но на двух реальных серверах
    # dev5 ровно 4096 байт стабильно дали HTTP 500/50001, а 4095 были приняты.
    # Оставляем один байт запаса; отметка об усечении входит в этот же предел.
    # JSON publish отдельно ограничен 8192 байтами при стандартной настройке ntfy.
    # ensure_ascii=False устраняет разрастание кириллицы, но кавычки и управляющие символы
    # всё равно экранируются; большой набор меток тоже занимает часть доступного объёма.

    text = truncate(message, 4095)
    payload: dict[str, object] = {
        "topic": config.topic, "message": text, "title": config.title,
        "priority": config.priority, "tags": list(config.tags),
    }
    if len(_encode_json(payload).encode("utf-8")) <= 8192:
        return payload

    marker = "\n[truncated]"
    payload["message"] = marker
    if len(_encode_json(payload).encode("utf-8")) > 8192:
        raise ValueError("ntfy display settings exceed the JSON request limit")

    # Подбираем самый длинный допустимый префикс за ограниченное число шагов.
    # Режем по символам Python: emoji и кириллица сохраняются целиком. Метаданные не меняем.
    lower, upper = 0, len(text)
    while lower < upper:
        middle = (lower + upper + 1) // 2
        candidate = text[:middle] + marker
        payload["message"] = candidate
        if len(candidate.encode("utf-8")) <= 4095 and len(_encode_json(payload).encode("utf-8")) <= 8192:
            lower = middle
        else:
            upper = middle - 1

    payload["message"] = text[:lower] + marker
    return payload
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print(
        "Модуль remote_watch.adapters.ntfy_notifications не предназначен для прямого запуска.",
    )
#------------------------------------------------------------------------------------------------------------------
