# Общие настройки развёртывания сервера и их проверка без запуска серверов.
#
# Version 1.1.2
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> DeploymentConfigError: Безопасная ошибка общего конфига
#    Конструктор:
#    -> __init__(): Код и место ошибки общего конфига
#
# -> ComponentConfig: Путь к настройкам и внутренний listener компонента
#    Специальные методы:
#    -> __post_init__(): Проверка пути и loopback-адреса
#
# -> CaddyConfig: Явное владение процессом Caddy
#    Специальные методы:
#    -> __post_init__(): Проверка режима и обязательных путей
#
# -> LifecycleConfig: Сроки запуска, наблюдения и остановки
#    Специальные методы:
#    -> __post_init__(): Проверка сроков и частоты наблюдения
#
# -> DeploymentConfig: Общие настройки двух независимых компонентов
#    Специальные методы:
#    -> __post_init__(): Проверка согласованности настроек сервера
#
# Функции:
# -> load_control_directory(): Поиск локального управления без чтения связанных конфигов
# -> load_deployment_config(): Чтение общего конфига и проверка связанных файлов
# -> check_log_directory(): Отказ от чужих файлов до изменения прав папки журналов
#
# Служебные функции:
# -> _read_json(): Ограниченное чтение строгого JSON
# -> _read_document(): Чтение JSON вместе с текстом для координат ошибок.
# -> _unique_object(): Отказ при повторном ключе объекта
# -> _reject_constant(): Отказ при NaN и Infinity
# -> _object(): Проверка известных и обязательных полей
# -> _path(): Разрешение пути относительно общего файла настроек сервера
# -> _absolute_path(): Проверка уже разрешённого пути
# -> _origin(): Проверка внешнего HTTPS origin
# -> _check_components(): Проверка существующих схем без открытия ресурсов


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from remote_watch.local_logging import _MONTHS

from .._config_diagnostics import JSON_HINTS, json_location, json_syntax_location, json_syntax_reason
from .._validation import require_int, require_text
from .application import AlertRecipientsError, ApplicationConfig, application_config
from .policy import RestartPolicy, _bounded_seconds

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Безопасная ошибка общего конфига
#------------------------------------------------------------------------------------------------------------------
class DeploymentConfigError(ValueError):
    """
    Expose fixed schema labels without paths, credentials or nested exceptions.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        code: str,
        field_name: str,
        *,
        component_error: Exception | None = None,
        ) -> None:

        """
        Retain only allowlisted error labels.

        :param code: Fixed diagnostic category.
        :type code: str

        :param field_name: Fixed deployment section name.
        :type field_name: str

        :param component_error: Sanitized error from a built-in component configuration loader.
        :type component_error: Exception | None
        """

        # code — категория ошибки, без исходного сообщения исключения.
        # field_name — раздел общей схемы; неизвестные ключи не выводятся.
        # component_error — копируем только безопасную диагностику штатного загрузчика.

        codes = ("config_read", "config_size", "config_json", "config_schema", "config_value",
                 "component_config", "path_unavailable", "operation_failed", "log_directory_shared",
                 "config_object", "config_missing", "config_unknown", "misplaced_trusted_time",
                 "control_access", "control_io")
        fields = ("config", "schema_version", "endpoint", "control_dir", "log_dir", "notifications",
                  "commands", "caddy", "lifecycle", "restart", "application", "application.icon_path",
                  "trusted_time", "application.alerts.remote_recipients")
        self.code = code if code in codes else "config_value"
        self.field = field_name if field_name in fields else "config"
        self.component_code: str | None = None
        self.component_field: str | None = None
        self.entry_indices: tuple[int, ...] = ()
        self.hint: str | None = {
            "config_missing": "В указанном объекте отсутствует обязательное поле. Сверьте его с шаблоном.",
            "config_unknown": "В объекте есть неизвестные поля. Сверьте их с шаблоном.",
            "config_object": "В указанном поле нужен JSON-объект {...}.",
            "config_schema": "В schema_version требуется целое число 1 или 2.",
            "misplaced_trusted_time": "Перенесите trusted_time на верхний уровень JSON из commands.config.",
            "config_json": "Проверьте синтаксис JSON и сохраните файл в UTF-8.",
            "config_read": "Проверьте путь к JSON и права чтения файла.",
            "config_size": "Размер JSON не должен превышать 1 MiB.",
            "config_value": ("Укажите до восьми получателей напрямую либо перечислите разные имена "
                             "из notifications.config в from_notification_gateway."
                             if self.field == "application.alerts.remote_recipients" else None),
            "path_unavailable": "Проверьте наличие и тип файла или каталога.",
            "control_access": "Операция с каталогом управления запрещена. Для установленной службы "
                              "используйте start-service.cmd. Для консольного режима проверьте права "
                              "учётной записи на каталог и файл manager.lock.",
            "control_io": "Не удалось открыть каталог управления или manager.lock. "
                          "Проверьте доступность каталога и состояние файловой системы.",
        }.get(self.code)

        # Загрузчики уже ограничивают коды, пути полей и подсказки своей схемой.
        # Исходное исключение не сохраняем; произвольные ошибки и подклассы не принимаем.
        if self.code == "component_config" and component_error is not None:
            from ..gateway.command_config import CommandConfigError
            from ..gateway.notification_json_config import NotificationGatewayConfigError

            if type(component_error) in (CommandConfigError, NotificationGatewayConfigError):
                self.component_code = component_error.code
                self.component_field = component_error.field
                if type(component_error) is CommandConfigError:
                    self.hint = component_error.hint
                else:
                    self.hint = component_error.hint or {
                        "config_read": "Проверьте путь к JSON и права чтения файла.",
                        "config_size": "Размер JSON не должен превышать 1 MiB.",
                        "config_json": "Проверьте UTF-8, синтаксис JSON и отсутствие повторяющихся ключей.",
                        "config_fields": "Сверьте обязательные и допустимые поля с шаблоном JSON.",
                        "config_schema": "В schema_version требуется целое число 1 или 2.",
                    }.get(component_error.code, "Проверьте указанный раздел настроек уведомлений.")

        super().__init__(f"Invalid deployment: code={self.code} field={self.field}")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Путь к настройкам и внутренний listener компонента
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ComponentConfig:
    """
    An enabled component using an existing configuration file and a loopback listener.

    :param config: Configuration file bound to this component or service.
    :type config: Path

    :param port: Numeric internal listener TCP port.
    :type port: int

    :param host: Explicit application host or component listener address.
    :type host: str
    """

    config: Path = field(repr=False)     # Абсолютный путь к прежнему конфигу компонента.
    port: int                            # TCP-порт внутреннего HTTP listener.
    host: str = "127.0.0.1"              # Числовой loopback-адрес, без DNS и wildcard.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка пути и loopback-адреса
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Require an absolute file path and a concrete loopback TCP endpoint.
        """

        _absolute_path(self.config)
        require_int(self.port, "port")
        if self.port > 65535:
            raise ValueError("port exceeds limit")

        if type(self.host) is not str or self.host not in ("127.0.0.1", "::1"):
            raise ValueError("explicit IPv4 or IPv6 loopback required")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Явное владение процессом Caddy
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CaddyConfig:
    """
    External Caddy remains independently owned; managed Caddy requires explicit persistent storage.

    :param mode: Explicit delivery or process ownership mode.
    :type mode: str

    :param executable: Installed executable; no download is performed.
    :type executable: Path | None

    :param config: Configuration file bound to this component or service.
    :type config: Path | None

    :param data_dir: Persistent Caddy data directory, including its original CA.
    :type data_dir: Path | None
    """

    mode: str = "external"                                     # external не даёт права управлять чужим процессом.
    executable: Path | None = field(default=None, repr=False)  # Уже установленный binary; без скачивания.
    config: Path | None = field(default=None, repr=False)      # Caddyfile для собственного дочернего процесса.
    data_dir: Path | None = field(default=None, repr=False)    # Постоянные данные Caddy, включая прежний CA.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка режима и обязательных путей
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Reject ambiguous ownership and incomplete managed configuration.
        """

        paths = (self.executable, self.config, self.data_dir)
        if self.mode == "external":
            if any(path is not None for path in paths):
                raise ValueError("external Caddy cannot contain managed paths")
        elif self.mode == "managed":
            for path in paths:
                _absolute_path(path)
        else:
            raise ValueError("unknown Caddy ownership mode")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Сроки запуска, наблюдения и остановки
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LifecycleConfig:
    """
    Monotonic deadlines for the future manager, independent of provider request timeouts.

    :param startup_timeout: Maximum startup wait, in seconds.
    :type startup_timeout: float

    :param shutdown_timeout: Maximum graceful shutdown wait, in seconds.
    :type shutdown_timeout: float

    :param kill_timeout: Final child termination wait, in seconds.
    :type kill_timeout: float

    :param heartbeat_interval: Child heartbeat interval, in seconds.
    :type heartbeat_interval: float

    :param heartbeat_timeout: Maximum permitted child heartbeat silence, in seconds.
    :type heartbeat_timeout: float
    """

    startup_timeout: float = 60.0        # Общий срок начального запуска всех собственных компонентов.
    shutdown_timeout: float = 30.0       # Общий срок мягкой остановки, секунды.
    kill_timeout: float = 5.0            # Дополнительный срок подтверждения принудительной остановки.
    heartbeat_interval: float = 1.0      # Частота наблюдения дочернего loop, секунды.
    heartbeat_timeout: float = 15.0      # Предельный возраст признака работающего loop.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка сроков и частоты наблюдения
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Validate finite deadlines and leave room for multiple heartbeat observations.
        """

        for name in ("startup_timeout", "shutdown_timeout", "kill_timeout",
                     "heartbeat_interval", "heartbeat_timeout"):
            _bounded_seconds(getattr(self, name), name)

        if self.heartbeat_interval < 0.1 or self.heartbeat_timeout < 3 * self.heartbeat_interval:
            raise ValueError("heartbeat intervals are inconsistent")

        if self.startup_timeout < self.heartbeat_timeout:
            raise ValueError("startup deadline is shorter than heartbeat deadline")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Общие настройки двух независимых компонентов
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DeploymentConfig:
    """
    Validated deployment paths and policies; construction does not acquire resources.

    :param endpoint: Provider or gateway base endpoint without credentials.
    :type endpoint: str

    :param control_dir: Private directory for manager ownership and local control.
    :type control_dir: Path

    :param log_dir: Dedicated directory for server-owned log files.
    :type log_dir: Path

    :param notifications: Notification component configuration, or None when disabled.
    :type notifications: ComponentConfig | None

    :param commands: Command component settings or application command definitions.
    :type commands: ComponentConfig | None

    :param caddy: Explicit external or managed Caddy ownership settings.
    :type caddy: CaddyConfig

    :param lifecycle: Finite startup, heartbeat and shutdown settings.
    :type lifecycle: LifecycleConfig

    :param restart: Finite component restart policy.
    :type restart: RestartPolicy

    :param application: Server UI and direct owner-notification settings.
    :type application: ApplicationConfig
    """

    endpoint: str = field(repr=False)        # Внешний HTTPS origin; не внутренний порт компонента.
    control_dir: Path = field(repr=False)    # Каталог будущего локального управления manager.
    log_dir: Path = field(repr=False)        # Отдельный каталог ограниченных служебных логов.
    notifications: ComponentConfig | None = None  # None отключает исходящий gateway.
    commands: ComponentConfig | None = None  # None отключает командный gateway.
    caddy: CaddyConfig = field(default_factory=CaddyConfig)  # Режим владения Caddy.
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)  # Сроки управления процессами.
    restart: RestartPolicy = field(default_factory=RestartPolicy)  # Лимит повторных запусков компонента.
    application: ApplicationConfig = field(default_factory=ApplicationConfig)  # Трей и сообщения владельцу.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка согласованности настроек сервера
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Reject empty deployments, ambiguous paths and shared listener ports.
        """

        _origin(self.endpoint)
        for path in (self.control_dir, self.log_dir):
            _absolute_path(path)

        if not isinstance(self.caddy, CaddyConfig) or not isinstance(self.lifecycle, LifecycleConfig):
            raise TypeError("deployment models required")

        if not isinstance(self.restart, RestartPolicy):
            raise TypeError("restart model required")

        if not isinstance(self.application, ApplicationConfig):
            raise TypeError("application model required")

        components = [item for item in (self.notifications, self.commands) if item is not None]
        if not components or any(not isinstance(item, ComponentConfig) for item in components):
            raise ValueError("at least one valid component required")

        # Разные порты упрощают одинаковую конфигурацию IPv4/IPv6 и исключают
        # неоднозначное проксирование. Внешний порт также не принадлежит backend.
        ports = [item.port for item in components]
        external_port = urlsplit(self.endpoint).port or 443
        if len(set(ports)) != len(ports) or external_port in ports:
            raise ValueError("listener ports must be distinct")

        # Control, логи и данные CA не должны вкладываться друг в друга:
        # будущая ротация/очистка логов не получает доступ к управлению и ключам.
        directories = [self.control_dir, self.log_dir]
        if self.caddy.data_dir is not None:
            directories.append(self.caddy.data_dir)

        for index, left in enumerate(directories):
            for right in directories[index + 1:]:
                if left == right or left in right.parents or right in left.parents:
                    raise ValueError("deployment directories overlap")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Поиск локального управления без чтения связанных конфигов
#------------------------------------------------------------------------------------------------------------------
def load_control_directory(
    path: str | Path,
    ) -> Path:

    """
    Locate control state even when a linked component config was removed or broken.

    :param path: Deployment JSON selected explicitly by the local operator.
    :type path: str | Path

    :return: Absolute private control directory without opening component configuration.
    :rtype: Path
    """

    # path — status/stop не зависят от исправности отредактированных конфигов компонентов.

    try:
        location = Path(path).resolve()
        root = _read_json(location)
        version = root.get("schema_version") if type(root) is dict else None
        if type(version) is not int or version not in (1, 2):
            raise DeploymentConfigError("config_schema", "schema_version")
        return _path(location, root["control_dir"])
    except DeploymentConfigError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise DeploymentConfigError("config_value", "control_dir") from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Чтение общего конфига и проверка связанных файлов
#------------------------------------------------------------------------------------------------------------------
def load_deployment_config(
    path: str | Path,
    ) -> DeploymentConfig:

    """
    Validate local deployment files without acquiring owners, stores or network clients.

    :param path: Deployment JSON file; relative references are based on its directory.
    :type path: str | Path

    :return: Immutable deployment configuration with absolute component paths.
    :rtype: DeploymentConfig
    """

    # path — общий конфиг; вложенные конфиги сохраняют собственную базу относительных путей.

    section = "config"
    document = ""
    try:
        location = Path(path).resolve()
        root, document = _read_document(location)
        _object(root, {"schema_version", "endpoint", "control_dir", "log_dir"},
                {"notifications", "commands", "caddy", "lifecycle", "restart", "application"})
        if type(root["schema_version"]) is not int or root["schema_version"] not in (1, 2):
            raise DeploymentConfigError("config_schema", "schema_version")

        section = "endpoint"
        _origin(root["endpoint"])
        directories = {}
        for section in ("control_dir", "log_dir"):
            directories[section] = _path(location, root[section])
            if directories[section].exists() and not directories[section].is_dir():
                raise DeploymentConfigError("path_unavailable", section)

        components = {}
        for section in ("notifications", "commands"):
            if section not in root:
                continue
            value = _object(root[section], {"config", "port"}, {"host"}, section)
            components[section] = ComponentConfig(config=_path(location, value["config"]),
                                                  port=value["port"], host=value.get("host", "127.0.0.1"))

        section = "caddy"
        value = _object(root.get("caddy", {"mode": "external"}), {"mode"},
                        {"executable", "config", "data_dir"}, section)
        caddy = CaddyConfig(mode=value["mode"], **{
            name: _path(location, item) for name, item in value.items() if name != "mode"})
        if caddy.mode == "managed":
            if not caddy.executable.is_file() or not caddy.config.is_file():
                raise DeploymentConfigError("path_unavailable", section)
            if caddy.data_dir.exists() and not caddy.data_dir.is_dir():
                raise DeploymentConfigError("path_unavailable", section)

        section = "lifecycle"
        value = _object(root.get(section, {}), set(), {"startup_timeout", "shutdown_timeout", "kill_timeout",
                                                     "heartbeat_interval", "heartbeat_timeout"}, section)
        lifecycle = LifecycleConfig(**value)
        section = "restart"
        value = _object(root.get(section, {}), set(),
                        {"max_restarts", "window", "initial_delay", "max_delay"}, section)
        restart = RestartPolicy(**value)

        section = "application"
        version = root["schema_version"]
        notification = components.get("notifications")
        from ..gateway.notification_json_config import NotificationGatewayConfigError

        try:
            application = application_config(root.get(section, {}), location.parent, version=version,
                                             notification_config=notification.config if notification else None)
        except NotificationGatewayConfigError as error:
            raise DeploymentConfigError("component_config", "notifications", component_error=error) from None
        except AlertRecipientsError:
            raise DeploymentConfigError("config_value", "application.alerts.remote_recipients") from None
        if application.icon_path is not None and not application.icon_path.is_file():
            raise DeploymentConfigError("path_unavailable", "application.icon_path")

        section = "config"
        deployment = DeploymentConfig(endpoint=root["endpoint"], caddy=caddy, lifecycle=lifecycle,
                                      restart=restart, application=application, **directories, **components)
        _check_components(deployment)
        return deployment
    except DeploymentConfigError as error:
        # Координаты командного файла уже добавил его загрузчик. Использовать
        # номера строк общего JSON для ошибки другого файла здесь нельзя.
        if error.component_code is None:
            place = json_location(document, error.field, entries=error.entry_indices)
            if place:
                error.hint = (error.hint or "") + place
        raise
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        error = DeploymentConfigError("config_value", section)
        error.hint = "Проверьте значения указанного раздела." + json_location(document, section)
        raise error from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Отказ от чужих файлов до изменения прав папки журналов
#------------------------------------------------------------------------------------------------------------------
def check_log_directory(
    path: Path,
    ) -> None:

    """
    Refuse shared log directories before the manager replaces their access permissions.

    :param path: Dedicated directory containing legacy files and calendar log directories.
    :type path: Path
    """

    # path — проверяется до private_directory: посторонний writer не должен потерять
    # доступ даже при неудачном запуске manager. Чужие имена в ошибку не попадают.

    try:
        if not path.exists():
            return

        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise DeploymentConfigError("log_directory_shared", "log_dir")

        pending = [path]
        count = 0
        while pending:
            directory = pending.pop()
            for entry in directory.iterdir():
                count += 1
                parts = entry.relative_to(path).parts
                if (count > 100000 or entry.is_symlink()
                        or getattr(entry.lstat(), "st_file_attributes", 0) & 0x400):
                    raise DeploymentConfigError("log_directory_shared", "log_dir")

                # Разрешаем только год/месяц/свои файлы. Ссылки и чужие подпапки
                # отвергаются до рекурсивной выдачи прав, включая старые пустые дни.
                if entry.is_dir():
                    valid = len(parts) == 1 and re.fullmatch(r"[1-9][0-9]{3}", entry.name)
                    if len(parts) == 2:
                        valid = entry.name in {f"{i:02d}. {name}" for i, name in enumerate(_MONTHS, 1)}
                    if not valid:
                        raise DeploymentConfigError("log_directory_shared", "log_dir")
                    pending.append(entry)
                    continue

                valid = len(parts) == 1 and re.fullmatch(
                    r"gateway_server\.jsonl(?:\.(?:[1-9]|1[0-9]|20))?", entry.name)
                if len(parts) == 3:
                    match = re.fullmatch(r"gateway_server_log_([0-9]{6})\.jsonl(?:\.(?:[1-9]|1[0-9]|20))?",
                                         entry.name)
                    if match:
                        stamp = match[1]
                        year, month = int(parts[0]), int(parts[1][:2])
                        try:
                            date(year, month, int(stamp[4:]))
                            valid = stamp[:4] == f"{year % 100:02d}{month:02d}"
                        except ValueError:
                            valid = False
                if not valid or not entry.is_file():
                    raise DeploymentConfigError("log_directory_shared", "log_dir")

    except OSError:
        raise DeploymentConfigError("path_unavailable", "log_dir") from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Ограниченное чтение строгого JSON
#------------------------------------------------------------------------------------------------------------------
def _read_json(
    path: Path,
    ) -> dict[str, Any]:

    """
    Read at most one MiB and reject duplicate keys and non-finite JSON constants.

    :param path: Explicit deployment file path.
    :type path: Path

    :return: Parsed JSON object; schema validation follows separately.
    :rtype: dict[str, Any]
    """

    # path — файл с потенциально приватными адресами; его содержимое не входит в ошибки.

    return _read_document(path)[0]
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Чтение JSON вместе с текстом для координат ошибок
#------------------------------------------------------------------------------------------------------------------
def _read_document(
    path: Path,
    ) -> tuple[dict[str, Any], str]:

    """
    Read one strict JSON document and keep text only for local diagnostic coordinates.

    :param path: Deployment JSON path.
    :type path: Path

    :return: Parsed JSON object and the decoded text used to parse it.
    :rtype: tuple[dict[str, Any], str]
    """

    # path — значения и путь файла не попадают в текст исключения.

    code = "config_read"
    try:
        with path.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        code = "config_size"
        if len(data) > 1024 * 1024:
            raise ValueError("configuration too large")
        code = "config_json"
        document = data.decode("utf-8-sig")
        value = json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(value) is not dict:
            raise DeploymentConfigError("config_object", "config")
        return value, document
    except DeploymentConfigError:
        raise
    except json.JSONDecodeError as error:
        diagnostic = DeploymentConfigError("config_json", "config")
        reason = json_syntax_reason(error)
        diagnostic.hint = JSON_HINTS.get(reason, diagnostic.hint) + json_syntax_location(error, reason)
        raise diagnostic from None
    except UnicodeDecodeError:
        diagnostic = DeploymentConfigError("config_json", "config")
        diagnostic.hint = JSON_HINTS["encoding"]
        raise diagnostic from None
    except (OSError, ValueError, RecursionError):
        raise DeploymentConfigError(code, "config") from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Отказ при повторном ключе объекта
#------------------------------------------------------------------------------------------------------------------
def _unique_object(
    pairs: list[tuple[str, Any]],
    ) -> dict[str, Any]:

    """
    Build a JSON object without silently replacing earlier keys.

    :param pairs: Object entries supplied by the JSON decoder.
    :type pairs: list[tuple[str, Any]]

    :return: Object with unique keys.
    :rtype: dict[str, Any]
    """

    # pairs — пары JSON до преобразования в словарь, пока дубликаты ещё различимы.

    result = {}
    for key, value in pairs:
        if key in result:
            error = DeploymentConfigError("config_json", "config")
            error.hint = JSON_HINTS["duplicate"]
            raise error
        result[key] = value

    return result
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Отказ при NaN и Infinity
#------------------------------------------------------------------------------------------------------------------
def _reject_constant(
    value: str,
    ) -> None:

    """
    Reject nonstandard numeric constants without echoing their source.

    :param value: Decoder token that must not be accepted.
    :type value: str
    """

    # value — нечисловая константа, недопустимая в настройках сроков и пределов.

    error = DeploymentConfigError("config_json", "config")
    error.hint = JSON_HINTS["constant"]
    raise error
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка известных и обязательных полей
#------------------------------------------------------------------------------------------------------------------
def _object(
    value: object,
    required: set[str],
    optional: set[str],
    section: str = "config",
    ) -> dict[str, Any]:

    """
    Require an object containing only declared schema keys.

    :param value: Candidate JSON object.
    :type value: object

    :param required: Keys that must be present.
    :type required: set[str]

    :param optional: Additional accepted keys.
    :type optional: set[str]

    :param section: Known section of the deployment schema.
    :type section: str

    :return: Validated object without copying private values into errors.
    :rtype: dict[str, Any]
    """

    # value — проверяемый узел JSON.
    # required — обязательные поля.
    # optional — допустимые дополнительные поля.
    # section — уже известная часть схемы, без имён из файла.

    if type(value) is not dict:
        raise DeploymentConfigError("config_object", section)
    missing = required - value.keys()
    if missing:
        error = DeploymentConfigError("config_missing", section)
        error.hint = "Добавьте обязательные поля: " + ", ".join(sorted(missing)) + "."
        raise error
    if section == "config" and "trusted_time" in value:
        raise DeploymentConfigError("misplaced_trusted_time", "trusted_time")

    names = value.keys() - required - optional
    if names:
        error = DeploymentConfigError("config_unknown", section)
        error.entry_indices = tuple(index for index, name in enumerate(value) if name in names)[:8]
        raise error

    return value
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Разрешение пути относительно общего файла настроек сервера
#------------------------------------------------------------------------------------------------------------------
def _path(
    location: Path,
    value: object,
    ) -> Path:

    """
    Resolve a literal path without environment or home expansion.

    :param location: Absolute deployment file path.
    :type location: Path

    :param value: Literal JSON path string.
    :type value: object

    :return: Absolute normalized path.
    :rtype: Path
    """

    # location — база путей только общего конфига.
    # value — буквальный путь; переменные окружения и ~ не раскрываются.

    require_text(value, "path", max_bytes=4096)
    if any(ord(char) < 32 for char in value):
        raise ValueError("control character in path")

    return (location.parent / value).resolve()
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка уже разрешённого пути
#------------------------------------------------------------------------------------------------------------------
def _absolute_path(
    value: object,
    ) -> None:

    """
    Require an absolute pathlib path for the typed configuration interface.

    :param value: Candidate resolved path.
    :type value: object
    """

    # value — в Python API пути задаются явно, без неявной привязки к cwd.

    if not isinstance(value, Path) or not value.is_absolute():
        raise ValueError("absolute Path required")

    if ".." in value.parts:
        raise ValueError("normalized path required")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка внешнего HTTPS origin
#------------------------------------------------------------------------------------------------------------------
def _origin(
    value: object,
    ) -> None:

    """
    Require an HTTPS origin without credentials, paths, query or fragments.

    :param value: External URL used by gateway clients.
    :type value: object
    """

    # value — адрес для клиентов; он не разрешается через DNS при проверке конфига.

    require_text(value, "endpoint", max_bytes=2048)
    if any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
        raise ValueError("invalid origin characters")

    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/")
            or parsed.username is not None or parsed.password is not None or "?" in value or "#" in value):
        raise ValueError("HTTPS origin required")

    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("invalid origin port")

    if parsed.netloc.endswith(":"):
        raise ValueError("empty origin port")

    # Не пропускаем произвольный текст в hostname. IPv6 проверяется отдельно;
    # DNS-имя может быть Unicode, но каждый его IDNA-label должен быть корректным.
    host = parsed.hostname
    if ":" in host:
        ipaddress.IPv6Address(host)
    else:
        encoded = host.encode("idna").decode("ascii")
        labels = encoded.removesuffix(".").split(".")
        if len(encoded) > 253 or any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
                                                     label) for label in labels):
            raise ValueError("invalid origin host")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Проверка существующих схем без открытия ресурсов
#------------------------------------------------------------------------------------------------------------------
def _check_components(
    config: DeploymentConfig,
    ) -> None:

    """
    Delegate to existing read-only validators, hiding nested paths and secret values.

    :param config: Structurally valid deployment configuration.
    :type config: DeploymentConfig
    """

    # config — проверенные ссылки; загрузчики компонентов не получают новую базу путей.

    from ..gateway.command_config import CommandConfigError, check_command_gateway
    from ..gateway.notification_json_config import NotificationGatewayConfigError, load_notification_gateway_config

    for name in ("notifications", "commands"):
        component = getattr(config, name)
        if component is None:
            continue
        try:
            if name == "notifications":
                load_notification_gateway_config(component.config)
            else:
                check_command_gateway(component.config)
        except (NotificationGatewayConfigError, CommandConfigError) as error:
            raise DeploymentConfigError("component_config", name, component_error=error) from None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль remote_watch.gateway_server.config не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
