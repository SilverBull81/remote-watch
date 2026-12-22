# Явные JSON-настройки командного сервера и клиента приложения.
#
# Version 1.1.2
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> CommandConfigError: Безопасная ошибка с названием раздела настроек
#    Конструктор:
#    -> __init__(): Безопасная диагностика структуры командного JSON
#
# -> ProviderBinding: Связь политики источника с настройками провайдера
#    Специальные методы:
#    -> __post_init__(): Проверка и фиксация настроек
#
# -> CommandGatewayConfig: Настройки отдельного командного сервера
#    Специальные методы:
#    -> __post_init__(): Проверка и фиксация настроек
#
# Функции:
# -> load_command_gateway(): Чтение и проверка серверных настроек
# -> check_command_gateway(): Проверка структуры без чтения окружения и сетевых запросов
# -> load_command_client(): Подготовка клиента с новой сессией и постоянным журналом
# -> read_command_json(): Чтение ограниченного строгого JSON
#
# Служебные функции:
# -> _read_command_document(): Чтение схемы вместе с текстом для координат ошибок.
# -> _gateway(): Проверка разделов серверного JSON
# -> _instances(): Проверка адресов и полных Identity экземпляров.
# -> _scope_sets(): Проверка именованных наборов без раскрытия их имён в ошибках.
# -> _scopes(): Выбор явного списка либо одного именованного набора прав.
# -> _credential(): Проверка и разрешение выбранного секрета
# -> _path(): Путь относительно файла настроек
# -> _schema(): Проверка версии командных настроек
# -> _keys(): Проверка обязательных и лишних полей
# -> _items(): Проверка конечного списка настроек
# -> _pairs(): Отказ от повторяющихся ключей JSON
# -> _constant(): Отказ от нечисловых JSON-констант


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import json
import re
import ssl
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_hex
from typing import Any

from remote_watch._config_diagnostics import JSON_HINTS, json_location, json_syntax_location, json_syntax_reason
from remote_watch._credentials import CredentialError, credential_options, resolve_token, validate_credentials
from remote_watch.adapters.command_http import HttpsCommandTransport
from remote_watch.adapters.ntfy_commands import NtfyCommandConfig
from remote_watch.adapters.telegram_commands import TelegramCommandConfig
from remote_watch.adapters.trusted_time import TimeSourceConfigError, TimeSourceSettings, parse_time_sources
from remote_watch.commands.client import CommandClient
from remote_watch.commands.hub_config import (
    CommandAccess,
    CommandHubConfig,
    CommandPrincipal,
    CommandSource,
    _strings,
)
from remote_watch.commands.protocol import CommandRegistration, describe_commands
from remote_watch.commands.registry import CommandRegistry
from remote_watch.commands.source_protocol import SourceTargets
from remote_watch.commands.sqlite_store import SQLiteCommandStore
from remote_watch.commands.storage import StoreRole
from remote_watch.events import Identity

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Безопасная ошибка с названием раздела настроек
#------------------------------------------------------------------------------------------------------------------
class CommandConfigError(ValueError):
    """
    Expose only a known configuration stage without values or nested exception details.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        field: str,
        code: str = "config_value",
        *,
        line: int | None = None,
        column: int | None = None,
        json_reason: str = "syntax",
        ) -> None:

        """
        Restrict the public diagnostic to known configuration sections.

        :param field: Known configuration section used for a fixed diagnostic.
        :type field: str

        :param code: Fixed failure category without configuration values.
        :type code: str

        :param line: Optional one-based JSON error line.
        :type line: int | None

        :param column: Optional one-based JSON error column.
        :type column: int | None

        :param json_reason: Allowlisted JSON failure category, never the parser message itself.
        :type json_reason: str
        """

        # field — известный раздел настроек для безопасной диагностики.
        # code — фиксированная причина, не содержащая секретов или пользовательских имён.
        # line — номер строки JSON; только целое в пределах размера файла.
        # column — номер столбца; сам фрагмент строки не выводится.
        # json_reason — известная причина ошибки JSON, без текста и значений файла.

        pattern = (r"(?:config(?:\.(?:schema_version|state_dir|targets|principals|sources|scope_sets|"
                   r"app_clients|remote_command_sources|command_sets|trusted_time))?|schema|"
                   r"targets(?:\[[0-9]{1,2}\](?:\.(?:service|environment|region|host|instance_id))?)?|"
                   r"hub|state_dir|trusted_time(?:\.sources(?:\[[0-3]\]"
                   r"(?:\.(?:provider|endpoint|accuracy|timeout))?)?)?|"
                   r"(?:scope_sets|command_sets)(?:\[[0-9]{1,2}\])?|"
                   r"client(?:\.(?:schema_version|(?:gateway_)?token(?:_env)?|identity|commands|endpoint|"
                   r"ca_file|state_file|owner_id|allow_loopback_http|display_mode))?|"
                   r"(?:principals|app_clients)(?:\[[0-9]{1,2}\])?"
                   r"(?:\.(?:(?:gateway_)?token(?:_env)?|name|targets|scopes|scope_set|command_set)|"
                   r"\.instances(?:\[[0-9]{1,2}\](?:\.(?:service|environment|region|host|instance_id))?)?)?|"
                   r"(?:sources|remote_command_sources)(?:\[[0-9]\])?(?:\.(?:source_id|source_name|provider|"
                   r"display_mode)|\.settings(?:\.(?:(?:telegram_|ntfy_)?token(?:_env)?|topic|reply_topic|"
                   r"actor_id|private_topic_confirmed|endpoint|allow_loopback_http))?|"
                   r"\.(?:access|sender_access)(?:\[[0-9]{1,3}\])?(?:\.(?:targets|scopes|scope_set|"
                   r"command_set|app_client_instances|actor_id|conversation_id|chat_id|user_id))?)?)")
        self.field = field if type(field) is str and re.fullmatch(pattern, field) else "config"
        known = {"config_value", "config_read", "config_json", "config_size", "config_schema",
                 "duplicate_principal_token", "duplicate_principal_name", "duplicate_identity",
                 "duplicate_instance",
                 "unknown_target", "unassigned_target", "duplicate_source", "duplicate_provider",
                 "credential_source", "credential_environment", "credential_value", "source_acl",
                 "ca_read", "ca_invalid", "endpoint_invalid", "config_missing", "config_unknown",
                 "config_object", "config_list", "scope_source", "unknown_scope_set",
                 "time_sources", "time_provider", "time_timeout", "time_accuracy", "time_endpoint",
                 "duplicate_time_source"}
        self.code = code if type(code) is str and code in known else "config_value"
        self.entry_indices: tuple[int, ...] = ()
        self.hint = {
            "scope_source": "Укажите ровно одно поле: scopes со списком или scope_set с именем набора.",
            "unknown_scope_set": "Указанный набор отсутствует в scope_sets; проверьте определение и ссылку.",
            "duplicate_principal_token": "У каждого приложения должен быть свой командный токен.",
            "duplicate_principal_name": "Имена principals должны различаться.",
            "duplicate_identity": "Каждая Identity должна принадлежать ровно одной учётной записи приложения.",
            "duplicate_instance": "Имена экземпляров должны различаться во всём командном конфиге.",
            "unknown_target": "Указанная цель отсутствует в разделе targets.",
            "unassigned_target": "Для каждой цели назначьте principal с правами приложения.",
            "duplicate_source": "Имена source_id должны различаться.",
            "duplicate_provider": "Для одного bot или топика допускается только один источник.",
            "source_acl": "Проверьте actor_id и conversation_id; для Telegram нужны числовые ID строками.",
            "credential_source": "Укажите ровно один источник: token или token_env.",
            "credential_environment": "В token_env нужно имя переменной; сам токен укажите в token.",
            "credential_value": "Проверьте наличие и формат токена в файле или выбранной переменной.",
            "ca_read": "Файл CA недоступен; относительный путь считается от файла настроек.",
            "ca_invalid": "Файл CA не содержит подходящего сертификата PEM.",
            "endpoint_invalid": "Нужен HTTPS-адрес gateway без credentials и пути операции.",
            "config_read": "Проверьте путь к JSON и права чтения файла.",
            "config_json": "Проверьте UTF-8, синтаксис JSON и отсутствие повторяющихся ключей.",
            "config_size": "Размер JSON не должен превышать 1 MiB.",
            "config_schema": "В schema_version требуется целое число 1 или 2.",
            "config_missing": "Отсутствует обязательное поле. Добавьте его в указанный раздел JSON.",
            "config_unknown": "В разделе есть неизвестные поля. Сверьте названия с шаблоном JSON.",
            "config_object": "В этом поле нужен JSON-объект {...}, а не список, строка или null.",
            "config_list": "В этом поле нужен непустой JSON-список [...] в пределах допустимого размера.",
            "time_sources": "Укажите от одного до четырёх объектов источников времени.",
            "time_provider": "Допустимые значения provider: utctime, timeapi и https_date.",
            "time_timeout": "Укажите числовой timeout от 0.1 до 3 секунд.",
            "time_accuracy": "Укажите числовую погрешность accuracy от 0 до 2 секунд.",
            "time_endpoint": "Укажите HTTPS-адрес источника без credentials, query и fragment.",
            "duplicate_time_source": "Этот источник времени уже указан в списке.",
        }.get(self.code, "Проверьте указанное поле настроек.")
        if self.field.startswith(("app_clients", "remote_command_sources", "client.gateway_token")):
            if self.code in {"credential_source", "credential_environment"}:
                token_field = self.field.rsplit(".", 1)[-1].removesuffix("_env")
                if self.code == "credential_source":
                    self.hint = f"Укажите ровно один источник: {token_field} или {token_field}_env."
                else:
                    self.hint = f"В {token_field}_env нужно имя переменной, значение укажите в {token_field}."
            else:
                self.hint = {
                    "duplicate_principal_name": "Имена app_clients должны различаться.",
                    "duplicate_source": "Имена source_name должны различаться.",
                    "unknown_target": "Укажите имя экземпляра из app_clients[].instances.",
                    "scope_source": "Укажите либо scopes со списком прав, либо имя из command_sets в command_set.",
                    "unknown_scope_set": "Указанный набор отсутствует в command_sets.",
                    "source_acl": "Для Telegram укажите user_id и chat_id строками с числовыми ID. "
                                  "Для ntfy укажите actor_id и conversation_id из настроек топика.",
                }.get(self.code, self.hint)

        if self.code == "config_json":
            if type(json_reason) is str and json_reason in JSON_HINTS:
                self.hint = JSON_HINTS[json_reason]
            if (type(line) is int and type(column) is int
                    and 1 <= line <= 1048577 and 1 <= column <= 1048577):
                self.hint += f" Строка {line}, столбец {column}."

        super().__init__(f"invalid command configuration: code={self.code} field={self.field}")
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Связь политики источника с настройками провайдера
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderBinding:
    """
    Pair one source policy with the provider settings that establish its actor identity.

    :param source_id: Stable ordered command-source identifier.
    :type source_id: str

    :param settings: Validated provider-specific configuration.
    :type settings: TelegramCommandConfig | NtfyCommandConfig

    :param command_display_mode: Default full, compact or text presentation for replies from this source.
    :type command_display_mode: str
    """

    source_id: str                              # Постоянный ID источника в журнале hub.
    settings: TelegramCommandConfig | NtfyCommandConfig = field(repr=False)  # Проверенные настройки провайдера.
    command_display_mode: str = "full"          # Оформление результатов при отсутствии режима клиента.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка и фиксация настроек
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Reject unsupported providers and unsafe source filenames in typed configuration.
        """

        if type(self.source_id) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.source_id) is None:
            raise ValueError("invalid source binding")

        if type(self.settings) not in (TelegramCommandConfig, NtfyCommandConfig):
            raise TypeError("invalid provider settings")

        if self.command_display_mode not in ("full", "compact", "text"):
            raise ValueError("invalid command display mode")
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Настройки отдельного командного сервера
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class CommandGatewayConfig:
    """
    Compose typed command-only gateway settings without starting network activity.

    :param state_dir: Persistent command journal directory shared across restarts.
    :type state_dir: Path

    :param hub: Command hub configuration or session authority.
    :type hub: CommandHubConfig

    :param targets: Explicit aliases for all configured application identities.
    :type targets: SourceTargets

    :param providers: Configured command provider bindings.
    :type providers: tuple[ProviderBinding, ...]

    :param time_sources: Explicit trusted UTC providers, independent of messenger credentials.
    :type time_sources: tuple[TimeSourceSettings, ...]
    """

    state_dir: Path                             # Постоянный каталог журналов; общий для перезапусков.
    hub: CommandHubConfig = field(repr=False)   # Отдельные секреты приложений и права команд.
    targets: SourceTargets                      # Явные адреса всех приложений.
    providers: tuple[ProviderBinding, ...]      # Не более восьми отдельных источников.
    time_sources: tuple[TimeSourceSettings, ...] = field(  # Независимые источники UTC, без I/O при создании.
        default_factory=lambda: parse_time_sources(None))

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка и фиксация настроек
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Reject ambiguous provider bindings before starting the server.
        """

        if type(self.hub) is not CommandHubConfig or type(self.targets) is not SourceTargets:
            raise TypeError("invalid command gateway config")

        if not 1 <= len(self.providers) <= 8 or any(type(item) is not ProviderBinding for item in self.providers):
            raise ValueError("invalid provider bindings")

        if len({item.source_id for item in self.providers}) != len(self.providers):
            raise ValueError("duplicate command provider")

        if {item.source_id for item in self.providers} != {source.source_id for source in self.hub.sources}:
            raise ValueError("missing command provider")

        identities = {identity for principal in self.hub.principals for identity in principal.identities}

        if identities != set(self.targets.aliases.values()):
            raise ValueError("command target mismatch")

        object.__setattr__(self, "state_dir", Path(self.state_dir))
        object.__setattr__(self, "providers", tuple(self.providers))
        if (type(self.time_sources) is not tuple or not 1 <= len(self.time_sources) <= 4
                or any(type(item) is not TimeSourceSettings for item in self.time_sources)):
            raise ValueError("invalid time sources")
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Чтение и проверка серверных настроек
#------------------------------------------------------------------------------------------------------------------
def load_command_gateway(
    path: str | Path,
    ) -> CommandGatewayConfig:

    """
    Read explicit server settings, resolving principal environment references only on this call.

    :param path: Server configuration JSON file.
    :type path: str | Path

    :return: Validated command-only gateway configuration.
    :rtype: CommandGatewayConfig
    """

    # path — путь к JSON командного шлюза.

    return _gateway(Path(path), True)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Проверка структуры без чтения окружения и сетевых запросов
#------------------------------------------------------------------------------------------------------------------
def check_command_gateway(
    path: str | Path,
    ) -> None:

    """
    Validate server structure without resolving environment values or contacting providers.

    :param path: Server configuration JSON file.
    :type path: str | Path
    """

    # path — путь к JSON, который проверяется без чтения секретов из окружения.

    _gateway(Path(path), False)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Подготовка клиента с новой сессией и постоянным журналом
#------------------------------------------------------------------------------------------------------------------
def load_command_client(
    path: str | Path,
    commands: CommandRegistry,
    ) -> CommandClient:

    """
    Build one fresh-session client from local settings while retaining its durable journal path.

    :param path: Command client JSON file containing the endpoint, identity and journal path.
    :type path: str | Path

    :param commands: Application-owned immutable callback registry.
    :type commands: CommandRegistry

    :return: Fresh-session client retaining the configured durable journal.
    :rtype: CommandClient
    """

    # path — путь к клиентскому JSON, от которого считаются ссылки на CA и журнал.
    # commands — реестр обработчиков, заданный приложением.

    field_name = "client"
    code = "config_value"
    token_field = "token"

    try:
        location = Path(path).resolve()
        value = read_command_json(location)
        token_field = "gateway_token" if _schema(value) == 2 else "token"
        _keys(value, {"schema_version", "identity", "endpoint", "state_file", "owner_id"},
              {token_field, token_field + "_env", "ca_file", "allow_loopback_http", "display_mode"}, field_name)
        token = _credential(value, True, token_field)

        # Новая сессия сохраняет исходную Identity и список обработчиков приложения.
        field_name = "client.identity"
        identity = Identity(**value["identity"])
        session = token_hex(16)
        field_name = "client.commands"
        capabilities = describe_commands(commands)
        field_name = "client.display_mode"
        # Пользовательский JSON уже относится к командам; в протоколе сохраняем
        # прежнее имя поля, чтобы не менять схемы и записанные запросы.
        registration = CommandRegistration(
            identity=identity, session_id=session, capabilities=capabilities,
            command_display_mode=value.get("display_mode"))

        # Транспорт получает полностью настроенный контекст. Относительный CA ищем рядом с JSON.
        context = ssl.create_default_context()
        if value.get("ca_file") is not None:
            field_name = "client.ca_file"
            try:
                context.load_verify_locations(str(_path(location, value["ca_file"])))
            except OSError as error:
                code = "ca_invalid" if isinstance(error, ssl.SSLError) else "ca_read"
                raise CommandConfigError(field_name, code) from None
        field_name, code = "client.endpoint", "endpoint_invalid"
        transport = HttpsCommandTransport(value["endpoint"], token, ssl_context=context,
                                         allow_loopback_http=value.get("allow_loopback_http", False))

        # Сессия становится новым поколением владельца прежнего журнала.
        field_name, code = "client.state_file", "config_value"
        state_file = _path(location, value["state_file"])
        field_name = "client.owner_id"
        store = SQLiteCommandStore(state_file, owner_id=value["owner_id"],
                                   generation=session, role=StoreRole.CLIENT)
        return CommandClient(registration, transport, store)
    except CommandConfigError:
        raise
    except CredentialError as error:
        key = token_field + ("_env" if error.field == "token_env" else "")
        raise CommandConfigError("client." + key, "credential_" + error.reason) from None
    except Exception:
        raise CommandConfigError(field_name, code) from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Чтение ограниченного строгого JSON
#------------------------------------------------------------------------------------------------------------------
def read_command_json(
    path: Path,
    ) -> dict[str, Any]:

    """
    Read at most one MiB of strict JSON without importing Python factories or revealing values.

    :param path: Local JSON configuration to open.
    :type path: Path

    :return: Strict JSON object read from the bounded configuration file.
    :rtype: dict[str, Any]
    """

    # path — путь к локальному JSON, который будет прочитан с ограничением размера.

    return _read_command_document(path)[0]
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Чтение схемы вместе с текстом для координат ошибок
#------------------------------------------------------------------------------------------------------------------
def _read_command_document(
    path: Path,
    ) -> tuple[dict[str, Any], str]:

    """
    Decode strict bounded JSON and keep the input only while validating its schema.

    :param path: Local command configuration file.
    :type path: Path

    :return: Validated JSON root and matching decoded text for local coordinate lookup.
    :rtype: tuple[dict[str, Any], str]
    """

    # path — единственное чтение документа; исходный текст в ошибки не добавляется.

    try:
        with path.open("rb") as stream:
            body = stream.read(1048577)
    except OSError:
        raise CommandConfigError("config", "config_read") from None

    try:
        if len(body) > 1048576:
            raise CommandConfigError("config", "config_size")
        document = body.decode("utf-8-sig")
        value = json.loads(document, object_pairs_hook=_pairs, parse_constant=_constant)
        if type(value) is not dict:
            raise CommandConfigError("config", "config_json", json_reason="object")
        return value, document
    except CommandConfigError:
        raise
    except UnicodeDecodeError:
        raise CommandConfigError("config", "config_json", json_reason="encoding") from None
    except json.JSONDecodeError as error:
        reason = json_syntax_reason(error)
        diagnostic = CommandConfigError("config", "config_json", json_reason=reason)
        diagnostic.hint += json_syntax_location(error, reason)
        raise diagnostic from None
    except Exception:
        raise CommandConfigError("config", "config_json") from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка разделов серверного JSON
#------------------------------------------------------------------------------------------------------------------
def _gateway(
    path: Path,
    resolve_environment: bool,
    ) -> CommandGatewayConfig:

    """
    Validate nested server sections using fixed error paths and exact allowed keys.

    :param path: Resolved server configuration JSON path.
    :type path: Path

    :param resolve_environment: Whether environment credentials may be resolved now.
    :type resolve_environment: bool

    :return: Validated command-only gateway configuration.
    :rtype: CommandGatewayConfig
    """

    # path — путь к серверному JSON, от которого считается state_dir.
    # resolve_environment — разрешать ли сейчас ссылки на переменные окружения.

    field_name = "config"
    document = ""

    try:
        path = path.resolve()
        value, document = _read_command_document(path)
        current = _schema(value) == 2
        clients_key, sources_key, sets_key = (
            ("app_clients", "remote_command_sources", "command_sets") if current
            else ("principals", "sources", "scope_sets")
        )
        instances_key, set_key = ("instances", "command_set") if current else ("targets", "scope_set")
        source_key, access_key = ("source_name", "sender_access") if current else ("source_id", "access")
        targets_key = "app_client_instances" if current else "targets"
        token_field = "gateway_token" if current else "token"
        token_env_field = token_field + "_env"
        required = {"schema_version", "state_dir", clients_key, sources_key}
        if not current:
            required.add("targets")
        _keys(value, required, {"hub", sets_key, "trusted_time"})
        scope_sets = _scope_sets(value.get(sets_key, {}), sets_key)

        aliases = {} if current else _instances(value["targets"], "targets")
        principals = []
        seen_tokens: set[str] = set()
        seen_environment: set[str] = set()
        seen_names: set[str] = set()
        seen_identities: set[Identity] = set()
        field_name = clients_key

        # Вложенные экземпляры сразу получают владельца. У клиента общий
        # набор прав для его экземпляров и собственный токен подключения.
        for index, raw in enumerate(_items(value[clients_key], 64, field_name)):
            client_path = field_name = f"{clients_key}[{index}]"
            _keys(raw, {"name", instances_key}, {token_field, token_env_field, "scopes", set_key}, field_name)
            scopes = _scopes(raw, scope_sets, field_name, set_key)
            token = _credential(raw, resolve_environment, token_field)
            environment = raw.get(token_env_field)
            if token in seen_tokens or (environment is not None and environment in seen_environment):
                key = token_env_field if environment is not None else token_field
                raise CommandConfigError(field_name + "." + key, "duplicate_principal_token")
            seen_tokens.add(token)
            if environment is not None:
                seen_environment.add(environment)

            field_name = f"{client_path}.{instances_key}"
            if current:
                owned = _instances(raw[instances_key], field_name)
                if owned.keys() & aliases.keys():
                    raise CommandConfigError(field_name, "duplicate_instance")
                if len(aliases) + len(owned) > 64:
                    raise CommandConfigError(field_name)
                aliases.update(owned)
                identities = tuple(owned.values())
            else:
                names = _items(raw[instances_key], 64, field_name)
                if any(type(name) is not str or name not in aliases for name in names):
                    raise CommandConfigError(field_name, "unknown_target")
                identities = tuple(aliases[name] for name in names)
            if len(set(identities)) != len(identities) or seen_identities.intersection(identities):
                raise CommandConfigError(field_name, "duplicate_identity")
            seen_identities.update(identities)
            field_name = client_path
            principal = CommandPrincipal(name=raw["name"], token=token, identities=identities, scopes=scopes)
            if principal.name in seen_names:
                raise CommandConfigError(field_name + ".name", "duplicate_principal_name")
            seen_names.add(principal.name)
            principals.append(principal)

        field_name = clients_key if current else "targets"
        targets = SourceTargets(aliases=aliases)
        if seen_identities != set(targets.aliases.values()):
            raise CommandConfigError(field_name, "unassigned_target")

        sources = []
        providers = []
        seen_providers = set()
        seen_sources: set[str] = set()
        field_name = sources_key

        # Автор определяется провайдером, а право отправить команду проверяется
        # отдельно от права приложения подключаться и исполнить эту команду.
        for index, raw in enumerate(_items(value[sources_key], 8, field_name)):
            source_path = field_name = f"{sources_key}[{index}]"
            _keys(raw, {source_key, "provider", "settings", access_key}, {"display_mode"}, field_name)
            source_id = raw[source_key]
            if type(source_id) is not str:
                raise CommandConfigError(f"{source_path}.{source_key}")
            if source_id in seen_sources:
                raise CommandConfigError(f"{source_path}.{source_key}", "duplicate_source")
            seen_sources.add(source_id)
            field_name += ".settings"
            settings = raw["settings"]
            provider = raw["provider"]
            if provider not in ("telegram", "ntfy"):
                raise CommandConfigError(f"{source_path}.provider")

            token_field = provider + "_token" if current else "token"
            optional = {token_field, token_field + "_env", "endpoint", "allow_loopback_http"}
            required = (
                {"topic", "reply_topic", "actor_id", "private_topic_confirmed"} if provider == "ntfy" else set()
            )
            _keys(settings, required, optional, field_name)
            if current and token_field in settings and token_field + "_env" in settings:
                raise CredentialError("token", "source")
            options = credential_options(settings, token_field)
            if provider == "telegram":
                config = TelegramCommandConfig(**options)
                # Один Telegram-бот имеет одного читателя, даже если обслуживает несколько чатов.
                marker = ("telegram", config.endpoint, config.token or config.token_env)
            else:
                config = NtfyCommandConfig(**options)
                marker = ("ntfy", config.endpoint, config.topic)
            if marker in seen_providers:
                raise CommandConfigError(field_name, "duplicate_provider")
            seen_providers.add(marker)

            access = []
            actor_key, chat_key = ("user_id", "chat_id") if current and provider == "telegram" else (
                "actor_id", "conversation_id")
            access_path = field_name = f"{source_path}.{access_key}"
            for rule_index, rule in enumerate(_items(raw[access_key], 256, field_name)):
                field_name = f"{access_path}[{rule_index}]"
                _keys(rule, {actor_key, chat_key, targets_key}, {"scopes", set_key}, field_name)
                scopes = _scopes(rule, scope_sets, field_name, set_key)
                actor, chat = rule[actor_key], rule[chat_key]
                if isinstance(config, NtfyCommandConfig):
                    if actor != config.actor_id or chat != config.topic:
                        raise CommandConfigError(field_name, "source_acl")
                elif (type(actor) is not str or not re.fullmatch(r"[1-9][0-9]{0,19}", actor)
                      or type(chat) is not str or not re.fullmatch(r"-?[0-9]{1,20}", chat)):
                    raise CommandConfigError(field_name, "source_acl")

                # Проверяем общий предел в ходе разворачивания списка целей в точные ACL.
                rule_targets = f"{field_name}.{targets_key}"
                for name in _items(rule[targets_key], 64, rule_targets):
                    if type(name) is not str or name not in targets.aliases:
                        raise CommandConfigError(rule_targets, "unknown_target")
                    if len(access) >= 256:
                        raise CommandConfigError(rule_targets)
                    access.append(CommandAccess(actor_id=actor, conversation_id=chat,
                                                identity=targets.aliases[name], scopes=scopes))
            field_name = f"{source_path}.{source_key}"
            sources.append(CommandSource(source_id=source_id, token=token_hex(32), access=tuple(access)))
            field_name = f"{source_path}.display_mode"
            providers.append(ProviderBinding(source_id=source_id, settings=config,
                                            command_display_mode=raw.get("display_mode", "full")))
        field_name = "hub"
        # Только известные конечные пределы: неизвестное поле не должно молча
        # оставить более широкое значение по умолчанию вместо ожидаемого запрета.
        limits = value.get("hub", {})
        _keys(limits, set(), {"session_ttl", "poll_timeout", "storage_timeout", "shutdown_timeout",
                             "refresh_interval", "time_retry_interval", "max_sessions", "max_pending",
                             "max_storage_waiters"}, field_name)
        hub = CommandHubConfig(principals=tuple(principals), sources=tuple(sources), **limits)
        field_name = "trusted_time"
        if "trusted_time" in value and value["trusted_time"] is None:
            raise CommandConfigError(field_name, "config_object")
        time_sources = parse_time_sources(value.get("trusted_time"))
        field_name = "state_dir"
        return CommandGatewayConfig(state_dir=_path(path, value["state_dir"]), hub=hub,
                                    targets=targets, providers=tuple(providers), time_sources=time_sources)
    except TimeSourceConfigError as error:
        diagnostic = CommandConfigError(error.field, error.reason)
        diagnostic.hint += json_location(document, diagnostic.field, entries=error.entry_indices)
        for item in error.related:
            detail = CommandConfigError(item.field, item.reason)
            location = json_location(document, detail.field, entries=item.entry_indices)
            diagnostic.hint += f" {detail.field} — {detail.hint}{location}"
        raise diagnostic from None
    except CommandConfigError as error:
        error.hint += json_location(document, error.field, entries=error.entry_indices)
        raise
    except CredentialError as error:
        key = token_field + ("_env" if error.field == "token_env" else "")
        diagnostic = CommandConfigError(field_name + "." + key, "credential_" + error.reason)
        diagnostic.hint += json_location(document, diagnostic.field)
        raise diagnostic from None
    except Exception:
        diagnostic = CommandConfigError(field_name)
        diagnostic.hint += json_location(document, diagnostic.field)
        raise diagnostic from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка адресов и полных Identity экземпляров
#------------------------------------------------------------------------------------------------------------------
def _instances(
    value: object,
    field_name: str,
    ) -> dict[str, Identity]:

    """
    Parse a bounded mapping of explicit command addresses to full identities.

    :param value: Untrusted instance mapping from the gateway JSON.
    :type value: object

    :param field_name: Known schema path to the mapping.
    :type field_name: str

    :return: Identity by unique command address.
    :rtype: dict[str, Identity]
    """

    # value — точные адреса, без поиска по service или по живым сессиям.
    # field_name — в диагностике используем индекс записи, без её имени.

    if type(value) is not dict:
        raise CommandConfigError(field_name, "config_object")
    if not 1 <= len(value) <= 64:
        raise CommandConfigError(field_name)

    parsed = {}
    for index, (name, identity) in enumerate(value.items()):
        location = f"{field_name}[{index}]"
        _keys(identity, {"service", "environment", "region", "host", "instance_id"}, set(), location)
        try:
            parsed[name] = Identity(**identity)
        except (TypeError, ValueError):
            raise CommandConfigError(location) from None
    return parsed
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка именованных наборов без раскрытия их имён в ошибках
#------------------------------------------------------------------------------------------------------------------
def _scope_sets(
    value: object,
    sets_key: str,
    ) -> dict[str, frozenset[str]]:

    """
    Validate every finite named scope list before any principal or actor rule references it.

    :param value: Optional scope_sets JSON object, or an empty mapping when omitted.
    :type value: object

    :param sets_key: Fixed top-level field for the selected JSON schema.
    :type sets_key: str

    :return: Immutable validated scope sets indexed by configuration-local names.
    :rtype: dict[str, frozenset[str]]
    """

    # value — имена служат только ссылками внутри JSON. В ошибке вместо имени
    # выводится его позиция, чтобы не раскрывать имя.
    # sets_key — поле выбранной схемы для безопасного пути к набору.

    if type(value) is not dict or len(value) > 64:
        raise CommandConfigError(sets_key, "config_object")

    result = {}
    for index, (name, scopes) in enumerate(value.items()):
        field_name = f"{sets_key}[{index}]"
        if type(name) is not str or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) is None:
            raise CommandConfigError(field_name)
        try:
            result[name] = _strings(frozenset(_items(scopes, 128, field_name)))
        except (ValueError, TypeError) as error:
            if isinstance(error, CommandConfigError):
                raise
            raise CommandConfigError(field_name) from None

    return result
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Выбор явного списка либо одного именованного набора прав
#------------------------------------------------------------------------------------------------------------------
def _scopes(
    value: dict[str, Any],
    scope_sets: dict[str, frozenset[str]],
    field_name: str,
    set_key: str,
    ) -> frozenset[str]:

    """
    Resolve exactly one explicit scope source without merging, inheritance or default grants.

    :param value: Principal or actor access rule with scopes or scope_set.
    :type value: dict[str, Any]

    :param scope_sets: Already validated named sets from the same gateway file.
    :type scope_sets: dict[str, frozenset[str]]

    :param field_name: Fixed indexed principal or access-rule path for diagnostics.
    :type field_name: str

    :param set_key: Fixed field pointing to a named set in this schema.
    :type set_key: str

    :return: The same immutable scope values accepted by existing runtime policies.
    :rtype: frozenset[str]
    """

    # value — наличие двух полей, даже с null, неоднозначно и запрещено.
    # scope_sets — только обычные списки, без ссылок на другие наборы и рекурсии.
    # field_name — безопасный путь к записи, без имён групп и токенов.
    # set_key — название поля ссылки в выбранной версии JSON.

    if "scopes" in value and set_key in value:
        raise CommandConfigError(field_name, "scope_source")
    if set_key in value:
        name = value[set_key]
        if type(name) is not str or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) is None:
            raise CommandConfigError(f"{field_name}.{set_key}")
        if name not in scope_sets:
            raise CommandConfigError(f"{field_name}.{set_key}", "unknown_scope_set")
        return scope_sets[name]

    if "scopes" not in value:
        raise CommandConfigError(field_name + ".scopes", "config_missing")
    try:
        return _strings(frozenset(_items(value["scopes"], 128, field_name + ".scopes")))
    except (ValueError, TypeError) as error:
        if isinstance(error, CommandConfigError):
            raise
        raise CommandConfigError(field_name + ".scopes") from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка и разрешение выбранного секрета
#------------------------------------------------------------------------------------------------------------------
def _credential(
    value: dict[str, Any],
    resolve_environment: bool,
    token_field: str,
    ) -> str:

    """
    Validate one literal or environment credential without exposing its origin or value.

    :param value: One client grant or the client configuration object.
    :type value: dict[str, Any]

    :param resolve_environment: Whether environment credentials may be resolved now.
    :type resolve_environment: bool

    :param token_field: Explicit gateway credential field in the selected schema.
    :type token_field: str

    :return: Resolved application command credential, or a validation-only surrogate.
    :rtype: str
    """

    # value — настройки одного клиента, включая имя поля с токеном.
    # resolve_environment — разрешать ли сейчас ссылки на переменные окружения.
    # token_field — имя поля текущей схемы, значение токена в диагностику не передаётся.

    env_field = token_field + "_env"
    if token_field != "token" and (token_field in value) == (env_field in value):
        raise CredentialError("token", "source")

    token, token_env = value.get(token_field), value.get(env_field)
    validate_credentials(token, token_env, "gateway")

    if resolve_environment or token is not None:
        return resolve_token(token, token_env, "gateway")

    # Суррогат используется только внутри check_command_gateway и никогда не возвращается
    # вызывающему коду. Настоящий loader всегда разрешает переменные окружения.
    return token_hex(32)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Путь относительно файла настроек
#------------------------------------------------------------------------------------------------------------------
def _path(
    location: Path,
    value: str,
    ) -> Path:

    """
    Resolve local data paths relative to the configuration file rather than the shell directory.

    :param location: Absolute path of the configuration file.
    :type location: Path

    :param value: Absolute or configuration-relative path string.
    :type value: str

    :return: Resolved local path relative to its configuration file.
    :rtype: Path
    """

    # location — абсолютный путь файла настроек.
    # value — локальный путь из JSON, абсолютный либо относительно файла настроек.

    if type(value) is not str or not value.strip() or "\0" in value:
        raise ValueError("invalid configuration path")

    return (location.parent / value).resolve()
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка версии командных настроек
#------------------------------------------------------------------------------------------------------------------
def _schema(
    value: dict[str, Any],
    ) -> int:

    """
    Require the command-specific JSON schema without accepting a Boolean as its version.

    :param value: Root command configuration object.
    :type value: dict[str, Any]

    :return: Explicit schema version used to select the allowed JSON keys.
    :rtype: int
    """

    # value — верхний объект командного JSON с обязательной schema_version.

    version = value.get("schema_version")
    if type(version) is not int or version not in (1, 2):
        raise CommandConfigError("schema", "config_schema")
    return version
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка обязательных и лишних полей
#------------------------------------------------------------------------------------------------------------------
def _keys(
    value: Any,
    required: set[str],
    optional: set[str],
    field_name: str = "config",
    ) -> None:

    """
    Reject missing and unknown keys before constructing typed objects.

    :param value: Decoded JSON value at the expected object position.
    :type value: Any

    :param required: Required JSON object keys.
    :type required: set[str]

    :param optional: Allowed optional object keys.
    :type optional: set[str]

    :param field_name: Safe schema path containing this object.
    :type field_name: str
    """

    # value — объект на проверяемом уровне JSON.
    # required — обязательные поля JSON-объекта.
    # optional — допустимые необязательные поля объекта.
    # field_name — фиксированный путь схемы, без имён целей и других значений пользователя.

    if type(value) is not dict:
        raise CommandConfigError(field_name, "config_object")

    # Название отсутствующего обязательного поля берётся из схемы. Неизвестный
    # ключ, напротив, может случайно содержать токен: его никогда не печатаем.
    missing = sorted(required - value.keys())
    if missing:
        raise CommandConfigError(field_name + "." + missing[0], "config_missing")

    if value.keys() - required - optional:
        error = CommandConfigError(field_name, "config_unknown")
        error.entry_indices = tuple(index for index, name in enumerate(value)
                                    if name not in required and name not in optional)[:8]
        raise error
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка конечного списка настроек
#------------------------------------------------------------------------------------------------------------------
def _items(
    value: Any,
    maximum: int,
    field_name: str = "config",
    ) -> list[Any]:

    """
    Require a nonempty bounded JSON list instead of accepting arbitrary iterables.

    :param value: Decoded JSON value at the expected array position.
    :type value: Any

    :param maximum: Maximum permitted number of JSON list items.
    :type maximum: int

    :param field_name: Safe schema path containing this list.
    :type field_name: str

    :return: Validated bounded JSON list.
    :rtype: list[Any]
    """

    # value — значение поля, для которого схема требует непустой список.
    # maximum — наибольшее допустимое число элементов списка JSON.
    # field_name — известное имя поля для понятного сообщения об ошибке.

    if type(value) is not list or not 1 <= len(value) <= maximum:
        raise CommandConfigError(field_name, "config_list")

    return value
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Отказ от повторяющихся ключей JSON
#------------------------------------------------------------------------------------------------------------------
def _pairs(
    pairs: list[tuple[str, Any]],
    ) -> dict[str, Any]:

    """
    Reject repeated JSON object keys at every nesting level.

    :param pairs: Field pairs from one JSON object.
    :type pairs: list[tuple[str, Any]]

    :return: Object assembled from unique JSON keys.
    :rtype: dict[str, Any]
    """

    # pairs — пары полей одного JSON-объекта, включая возможные повторы.

    result = {}

    for key, value in pairs:
        if key in result:
            raise CommandConfigError("config", "config_json", json_reason="duplicate")
        result[key] = value

    return result
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Отказ от нечисловых JSON-констант
#------------------------------------------------------------------------------------------------------------------
def _constant(
    value: str,
    ) -> None:

    """
    Reject nonfinite JSON constants without including them in diagnostics.

    :param value: Nonstandard numeric token reported by the JSON parser.
    :type value: str
    """

    # value — NaN или Infinity, обнаруженный при чтении JSON.

    raise CommandConfigError("config", "config_json", json_reason="constant")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль command_config не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
