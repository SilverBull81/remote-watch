# Чтение локальной JSON-конфигурации gateway без исполнения Python-кода.
#
# Version 1.1.3
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Константы:
# -> MAX_CONFIG_BYTES: Наибольший размер файла настроек, байт.
#
# Классы:
# -> NotificationGatewayConfigError: Ошибка с фиксированной категорией и разделом схемы
#    Конструктор:
#    -> __init__(): Безопасные поля ошибки настроек уведомлений
#
# Функции:
# -> load_notification_gateway_config(): Чтение и проверка локального JSON-файла
# -> load_operator_recipients(): Загрузка явно выбранных получателей для прямой отправки.
#
# Служебные функции:
# -> _read_gateway_document(): Чтение и проверка верхнего уровня JSON.
# -> _object(): Проверка допустимых и обязательных полей
# -> _items(): Проверка размера списка настроек
# -> _unique_object(): Запрет повторяющихся ключей JSON
# -> _invalid_constant(): Отклонение нестандартных чисел JSON
# -> _principal(): Создание точных прав одного приложения
# -> _destination(): Создание настроек выбранного адаптера без сети
# -> _credential_source(): Проверка явного выбора token либо token_env в JSON


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from remote_watch._credentials import CREDENTIAL_HINTS, CredentialError, credential_options
from remote_watch.config import Destination, RetryPolicy
from remote_watch.events import Identity
from remote_watch.gateway.notification_config import NotificationGatewayPrincipal, NotificationGatewayServerConfig

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КОНСТАНТЫ
#******************************************************************************************************************

MAX_CONFIG_BYTES = 1024 * 1024

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Ошибка с фиксированной категорией и разделом схемы
#------------------------------------------------------------------------------------------------------------------
class NotificationGatewayConfigError(ValueError):
    """
    Expose only fixed validation categories and schema field names.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        code: str,
        field: str,
        reason: str | None = None,
        ) -> None:

        """
        Keep safe diagnostic labels without the source exception.

        :param code: Fixed error category selected by the loader.
        :type code: str

        :param field: Fixed schema group selected by the loader.
        :type field: str

        :param reason: Optional fixed credential explanation.
        :type reason: str | None
        """

        # code - категория, заданная загрузчиком, а не текстом JSON.
        # field - раздел известной схемы, без неизвестных ключей и значений.
        # reason - фиксированное объяснение ошибки токена.

        self.code = code if code in ("config_read", "config_size", "config_json", "config_fields",
                                      "config_schema", "config_value", "command_config_given") else "config_value"
        fields = ("config", "schema_version", "destinations", "principals", "remote_recipients", "app_clients",
                  "gateway")

        # В путь попадают только ключи схемы и позиции, без имён и значений из JSON.
        pattern = (r"(?:(?:destinations|remote_recipients)\[[0-9]{1,2}\]\.settings\."
                   r"(?:token|telegram_token|ntfy_token)(?:_env)?|"
                   r"(?:principals|app_clients)\[[0-9]{1,3}\]\.(?:token|gateway_token)(?:_env)?)")
        self.field = field if field in fields or re.fullmatch(pattern, field) else "config"
        self.reason = reason if isinstance(reason, str) and reason in CREDENTIAL_HINTS else None
        self.hint = CREDENTIAL_HINTS.get(self.reason)
        if self.reason == "source":
            token_field = self.field.rsplit(".", 1)[-1].removesuffix("_env")
            if token_field in {"gateway_token", "telegram_token", "ntfy_token"}:
                self.hint = f"Укажите ровно один источник: {token_field} или {token_field}_env."
        if self.code == "command_config_given":
            self.hint = ("Передан конфиг командного канала. Проверьте его через "
                         "python -m remote_watch.gateway.commands --config <файл> --check-config. "
                         "Модуль remote_watch.gateway принимает конфиг уведомлений.")
        super().__init__(f"Invalid gateway JSON configuration: code={self.code} field={self.field}")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Чтение и проверка локального JSON-файла
#------------------------------------------------------------------------------------------------------------------
def load_notification_gateway_config(
    path: str | Path,
    ) -> NotificationGatewayServerConfig:

    """
    Read either JSON schema without resolving secrets or opening network clients.

    :param path: Local configuration file.
    :type path: str | Path

    :return: Validated server configuration with lazy provider factories.
    :rtype: NotificationGatewayServerConfig
    """

    # path - путь к локальному файлу настроек.

    # Ограничиваем чтение до разбора JSON. Файл может содержать локальные адреса,
    # поэтому ошибки наружу возвращаются без его содержимого и значений полей.

    root, version = _read_gateway_document(path)
    recipients_field = "remote_recipients" if version == 2 else "destinations"
    clients_field = "app_clients" if version == 2 else "principals"
    field = recipients_field
    try:
        # Те же модели проверяют Identity, права и лимиты обеих схем.
        destinations = []
        for index, item in enumerate(_items(root[recipients_field], 64)):
            try:
                destinations.append(_destination(item, version))
            except CredentialError as error:
                token_field = error.field if version == 1 else item["provider"] + "_" + error.field
                raise NotificationGatewayConfigError(
                    "config_value", f"{field}[{index}].settings.{token_field}", error.reason,
                ) from None

        field = clients_field
        principals = []
        for index, item in enumerate(_items(root[clients_field], 256)):
            try:
                principals.append(_principal(item, version))
            except CredentialError as error:
                token_field = "gateway_" + error.field if version == 2 else error.field
                raise NotificationGatewayConfigError(
                    "config_value", f"{field}[{index}].{token_field}", error.reason,
                ) from None
        field = "gateway"
        options = _object(root.get("gateway", {}), {
            "capacity", "body_timeout", "attempt_timeout", "startup_timeout",
            "shutdown_timeout", "future_tolerance", "clock_skew_tolerance", "destination_interval",
        })
        return NotificationGatewayServerConfig(
            destinations=tuple(destinations),
            principals=tuple(principals),
            **options,
        )
    except NotificationGatewayConfigError:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise NotificationGatewayConfigError("config_value", field) from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Загрузка явно выбранных получателей для прямой отправки
#------------------------------------------------------------------------------------------------------------------
def load_operator_recipients(
    path: Path,
    names: tuple[str, ...],
    display_mode: str | None,
    ) -> tuple[Destination, ...]:

    """
    Reuse recipient definitions without connecting to a running notification gateway.

    :param path: Configured notification gateway JSON file.
    :type path: Path

    :param names: Explicit, unique recipient names in operator delivery order.
    :type names: tuple[str, ...]

    :param display_mode: Optional replacement for the notification presentation.
    :type display_mode: str | None

    :return: Independent lazy direct destinations for operator alerts.
    :rtype: tuple[Destination, ...]
    """

    # path — только файл, указанный в notifications.config общего конфига.
    # names — адресаты оповещений, перечисленные оператором.
    # display_mode — общий режим оформления только для служебных сообщений.

    root, version = _read_gateway_document(path)
    recipients_field, name_key = ("remote_recipients", "name") if version == 2 else ("destinations", "alias")
    try:
        definitions = {item[name_key]: item for item in _items(root[recipients_field], 64)}
        if len(definitions) != len(root[recipients_field]):
            raise ValueError("duplicate recipient")
    except (KeyError, TypeError, ValueError):
        raise NotificationGatewayConfigError("config_value", recipients_field) from None

    if not set(names) <= definitions.keys():
        raise ValueError("unknown operator recipient")

    # Новый объект настроек не меняет оформление уведомлений приложений.
    destinations = []
    for name in names:
        item = definitions[name]
        if display_mode is not None:
            settings = {**item["settings"], "display_mode": display_mode}
            settings.pop("display_fields", None)
            item = {**item, "settings": settings}
        destinations.append(_destination(item, version))
    return tuple(destinations)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Чтение и проверка верхнего уровня JSON
#------------------------------------------------------------------------------------------------------------------
def _read_gateway_document(
    path: str | Path,
    ) -> tuple[dict[str, Any], int]:

    """
    Read a bounded JSON file and verify version-specific top-level keys.

    :param path: Local notification gateway configuration file.
    :type path: str | Path

    :return: Checked root object and its explicit schema version.
    :rtype: tuple[dict[str, Any], int]
    """

    # path — локальный JSON с ограничением размера до чтения.

    code, field = "config_read", "config"
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_CONFIG_BYTES + 1)
        code = "config_size"
        if len(data) > MAX_CONFIG_BYTES:
            raise ValueError("configuration is too large")
        code = "config_json"
        root = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                          parse_constant=_invalid_constant)
        code = "config_fields"
        legacy_command = {"schema_version", "state_dir", "targets", "principals", "sources"}
        current_command = {"schema_version", "state_dir", "app_clients", "remote_command_sources"}
        if type(root) is dict and (legacy_command <= root.keys() or current_command <= root.keys()):
            raise NotificationGatewayConfigError("command_config_given", "config") from None
        if type(root) is not dict or "schema_version" not in root:
            raise NotificationGatewayConfigError(code, field) from None
        version = root["schema_version"]
        if type(version) is not int or version not in (1, 2):
            raise NotificationGatewayConfigError("config_schema", "schema_version") from None

        recipient_keys = {"remote_recipients", "app_clients"} if version == 2 else {"destinations", "principals"}
        required = {"schema_version", *recipient_keys}
        return _object(root, required | {"gateway"}, required), version
    except NotificationGatewayConfigError:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise NotificationGatewayConfigError(code, field) from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка допустимых и обязательных полей
#------------------------------------------------------------------------------------------------------------------
def _object(
    value: Any,
    allowed: set[str],
    required: set[str] | None = None,
    ) -> dict[str, Any]:

    """
    Reject unknown fields and missing required fields in a JSON object.

    :param value: Decoded JSON value.
    :type value: Any

    :param allowed: Allowed field names.
    :type allowed: set[str]

    :param required: Required field names or None.
    :type required: set[str] | None

    :return: Dictionary containing only allowed fields and all required fields.
    :rtype: dict[str, Any]
    """

    # value - значение, прочитанное из JSON.
    # allowed - набор допустимых имён полей.
    # required - обязательные поля либо отсутствие требований.

    if not isinstance(value, dict) or not set(value) <= allowed:
        raise ValueError("invalid configuration object")

    if required is not None and not required <= set(value):
        raise ValueError("missing required fields")

    return value
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка размера списка настроек
#------------------------------------------------------------------------------------------------------------------
def _items(
    value: Any,
    maximum: int,
    ) -> list[Any]:

    """
    Accept only a nonempty bounded JSON array.

    :param value: Decoded JSON value.
    :type value: Any

    :param maximum: Maximum number of entries.
    :type maximum: int

    :return: Validated nonempty list within the configured item limit.
    :rtype: list[Any]
    """

    # value - значение, прочитанное из JSON.
    # maximum - предельное число элементов.

    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError("invalid configuration array")

    return value
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Запрет повторяющихся ключей JSON
#------------------------------------------------------------------------------------------------------------------
def _unique_object(
    pairs: list[tuple[str, Any]],
    ) -> dict[str, Any]:

    """
    Prevent later duplicate keys from silently replacing access rules.

    :param pairs: Ordered JSON key-value pairs.
    :type pairs: list[tuple[str, Any]]

    :return: Decoded object with distinct JSON keys.
    :rtype: dict[str, Any]
    """

    # pairs - пары ключей и значений до объединения в словарь.

    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value

    return result
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Отклонение нестандартных чисел JSON
#------------------------------------------------------------------------------------------------------------------
def _invalid_constant(
    value: str,
    ) -> None:

    """
    Reject nonstandard JSON numeric constants.

    :param value: Decoded JSON value.
    :type value: str
    """

    # value - значение, прочитанное из JSON.

    raise ValueError("nonstandard JSON constant")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Создание точных прав одного приложения
#------------------------------------------------------------------------------------------------------------------
def _principal(
    value: Any,
    version: int,
    ) -> NotificationGatewayPrincipal:

    """
    Construct one explicitly authorized application identity.

    :param value: Decoded JSON value.
    :type value: Any

    :param version: Notification gateway JSON schema version.
    :type version: int

    :return: Validated application credential and exact gateway permissions.
    :rtype: NotificationGatewayPrincipal
    """

    # value — учётные данные и разрешённые получатели одного клиента.
    # version — определяет имена JSON-полей.

    aliases_field, token_field = ("allowed_remote_recipients", "gateway_token") if version == 2 else (
        "aliases", "token")
    required = {"name", "identity", aliases_field}
    allowed = required | {token_field, token_field + "_env", "capacity", "min_interval"}
    settings = credential_options(_object(value, allowed, required), token_field)
    settings["aliases"] = settings.pop(aliases_field)
    _credential_source(settings)
    identity_fields = {"service", "environment", "region", "host", "instance_id"}
    settings["identity"] = Identity(**_object(settings["identity"], identity_fields, identity_fields))
    return NotificationGatewayPrincipal(**settings)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Создание настроек выбранного адаптера без сети
#------------------------------------------------------------------------------------------------------------------
def _destination(
    value: Any,
    version: int = 1,
    ) -> Destination:

    """
    Build a lazy direct destination from the fixed list of supported providers.

    :param value: Decoded JSON value.
    :type value: Any

    :param version: Notification gateway or server JSON schema version.
    :type version: int

    :return: Destination configured with a lazy factory for an allowed provider.
    :rtype: Destination
    """

    # value — полный объект получателя.
    # version — определяет ключ имени и поля токена.

    name_key = "name" if version == 2 else "alias"
    required = {name_key, "provider", "settings"}
    settings = _object(value, required | {"timeouts"}, required)
    timeouts = _object(settings.get("timeouts", {}), {"connect_timeout", "attempt_timeout", "ttl"})
    retry = RetryPolicy(max_attempts=1, **timeouts)

    # JSON не выбирает импортируемый модуль или функцию. Произвольные адаптеры
    # остаются доступны через явно доверенную Python-фабрику. Здесь создаются
    # только настройки: literal-токены проверяются сразу, окружение читается при запуске.
    if settings["provider"] == "telegram":
        from remote_watch.adapters.telegram_notifications import TelegramConfig

        token_field = "telegram_token" if version == 2 else "token"
        options = _object(settings["settings"], {
            token_field, token_field + "_env", "chat_id", "endpoint", "message_thread_id",
            "disable_notification", "allow_http", "display_mode", "display_fields",
        }, {"chat_id"})
        options = credential_options(options, token_field)
        _credential_source(options)
        provider = TelegramConfig(**options)
    elif settings["provider"] == "ntfy":
        from remote_watch.adapters.ntfy_notifications import NtfyConfig

        token_field = "ntfy_token" if version == 2 else "token"
        options = _object(settings["settings"], {
            "topic", token_field, token_field + "_env", "endpoint", "title", "priority", "tags", "allow_http",
            "display_mode", "display_fields",
        }, {"topic"})
        options = credential_options(options, token_field)
        _credential_source(options)
        provider = NtfyConfig(**options)
    else:
        raise ValueError("unsupported gateway provider")

    return provider.destination(settings[name_key], retry=retry)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка явного выбора token либо token_env в JSON
#------------------------------------------------------------------------------------------------------------------
def _credential_source(
    settings: dict[str, Any],
    ) -> None:

    """
    Require one explicit credential key, preserving anonymous token_env=null.

    :param settings: Validated settings object with known keys.
    :type settings: dict[str, Any]
    """

    # settings - объект со стандартными ключами схемы.

    # Проверяем наличие ключей, а не истинность значений: token вместе с token_env=null
    # тоже неоднозначен. Пустая строка и token=null не включают анонимную отправку.

    if ("token" in settings) == ("token_env" in settings):
        raise CredentialError("token", "source")

    if "token" in settings and settings["token"] is None:
        raise CredentialError("token", "value")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print(
        "Модуль remote_watch.gateway.notification_json_config не предназначен для прямого запуска.",
    )
#------------------------------------------------------------------------------------------------------------------
