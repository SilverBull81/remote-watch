# Настройки интерфейса и независимых оповещений владельца gateway server.
#
# Version 1.1.2
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-131016
#
# Классы:
# -> ApplicationConfig: Трей, ротация журналов и прямые каналы владельца
#    Специальные методы:
#    -> __post_init__(): Проверка типов и конечных пределов настроек
#
# -> AlertRecipientsError: Ошибка выбора получателей служебных оповещений.
#
# -> OperatorAlerts: Ограничение повторов и доставка служебных сообщений
#    Конструктор:
#    -> __init__(): Состояние и настройки независимой доставки владельцу
#    Интерфейс:
#    -> start(): Подготовка ресурсов и запуск фоновой работы
#    -> observe(): Учёт сбоя или восстановления с ограничением повторов
#    -> notify_started(): Одно сообщение после готовности компонентов
#    -> notify_stopping(): Одно сообщение о плановой остановке без выдержки
#    -> close(): Освобождение только собственных ресурсов
#    -> stats(): Счётчики попыток доставки служебных оповещений
#
# Функции:
# -> application_config(): Разбор настроек без разрешения секретов или сетевых вызовов.
#
# Служебные функции:
# -> _alert_recipients(): Независимые каналы по явным настройкам или списку имён.


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path

from remote_watch._validation import require_int, require_number
from remote_watch.commands.source_health import validate_source_health, validate_source_labels
from remote_watch.config import DeliveryMode, Destination, Route, RuntimeConfig, WatcherConfig
from remote_watch.events import Identity
from remote_watch.gateway.notification_json_config import (
    NotificationGatewayConfigError,
    _destination,
    load_operator_recipients,
)
from remote_watch.gateway_server.messages import REASONS, STATES
from remote_watch.gateway_server.presentation import operator_notice
from remote_watch.watcher import RemoteWatcher

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Трей, ротация журналов и прямые каналы владельца
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ApplicationConfig:
    """
    Keep optional operator presentation separate from component credentials and routing.

    :param ui: Headless or interactive Windows tray mode.
    :type ui: str

    :param log_max_bytes: Maximum server log file size before rotation, in bytes.
    :type log_max_bytes: int

    :param log_backups: Number of rotated server log files retained.
    :type log_backups: int

    :param cooldown: Minimum interval between owner notices for one component, in seconds.
    :type cooldown: float

    :param grace_period: Delay before reporting transient command-source or trusted-time failures.
    :type grace_period: float

    :param destinations: Notification destinations or their observed health snapshots.
    :type destinations: tuple[Destination, ...]

    :param icon_path: Configured tray icon path, or None for the packaged default.
    :type icon_path: Path | None
    """

    ui: str = "headless"                         # headless либо Windows tray.
    log_max_bytes: int = 1048576                 # Размер одного служебного журнала.
    log_backups: int = 5                         # Количество архивов журнала.
    cooldown: float = 60.0                       # Минимальный интервал сообщений одного компонента.
    destinations: tuple[Destination, ...] = field(default=(), repr=False)  # Прямые каналы владельца.
    icon_path: Path | None = field(default=None, repr=False)  # Своя иконка; None — встроенный логотип.
    grace_period: float = 0.0                    # Выдержка кратких сбоев команд; 0 — сообщать сразу.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка типов и конечных пределов настроек
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Validate finite bounds and direct operator-only channels.
        """

        if self.ui not in ("headless", "tray"):
            raise ValueError("invalid application UI")

        if self.icon_path is not None and (
                not isinstance(self.icon_path, Path) or not self.icon_path.is_absolute()):
            raise ValueError("absolute icon path required")

        require_int(self.log_max_bytes, "log_max_bytes", 4096)
        require_int(self.log_backups, "log_backups", 1)
        require_number(self.cooldown, "cooldown")
        require_number(self.grace_period, "grace_period", allow_zero=True)
        if self.grace_period > 3600:
            raise ValueError("invalid alert grace period")
        if self.log_max_bytes > 100 * 1024 * 1024 or self.log_backups > 20 or not 1 <= self.cooldown <= 86400:
            raise ValueError("invalid application limits")

        if type(self.destinations) is not tuple or len(self.destinations) > 8:
            raise ValueError("invalid operator destinations")

        if any(not isinstance(item, Destination) or item.provider not in ("telegram", "ntfy")
               or item.mode is not DeliveryMode.DIRECT
               for item in self.destinations):
            raise ValueError("invalid operator destination")

        if len({item.destination_id for item in self.destinations}) != len(self.destinations):
            raise ValueError("duplicate operator destination")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Разбор настроек без разрешения секретов или сетевых вызовов.
#------------------------------------------------------------------------------------------------------------------
def application_config(
    value: object,
    base_dir: Path | None = None,
    *,
    version: int = 1,
    notification_config: Path | None = None,
    ) -> ApplicationConfig:

    """
    Parse a small JSON section using the existing direct-provider configuration schema.

    :param value: Untrusted application section from the deployment file.
    :type value: object

    :param base_dir: Deployment directory for relative icon paths, or None for absolute paths only.
    :type base_dir: Path | None

    :param version: Explicit deployment JSON schema version.
    :type version: int

    :param notification_config: Notification gateway JSON referenced by the deployment, if present.
    :type notification_config: Path | None

    :return: Validated lazy settings without credential resolution or filesystem writes.
    :rtype: ApplicationConfig
    """

    # value — только фиксированные ключи; тела ошибок провайдера не выводятся.
    # base_dir — каталог общего конфига для относительного пути значка.
    # version — формат получателей из schema_version общего конфига.
    # notification_config — единственный файл, из которого допустимо брать получателей по имени.

    if type(value) is not dict or set(value) - {"ui", "icon_path", "log_max_bytes", "log_backups", "alerts"}:
        raise ValueError("invalid application settings")

    settings = {key: item for key, item in value.items() if key not in {"alerts", "icon_path"}}
    icon = value.get("icon_path")
    if icon is not None:
        if type(icon) is not str or not icon.strip() or "\x00" in icon:
            raise ValueError("invalid icon path")
        path = Path(icon)
        if not path.is_absolute():
            if base_dir is None:
                raise ValueError("icon base directory required")
            path = base_dir / path
        settings["icon_path"] = path.resolve()

    alerts = value.get("alerts", {})
    recipients_field = "remote_recipients" if version == 2 else "destinations"
    if type(alerts) is not dict or set(alerts) - {recipients_field, "cooldown", "grace_period"}:
        raise ValueError("invalid alert settings")

    try:
        destinations = _alert_recipients(alerts.get(recipients_field, []), version, notification_config)
    except NotificationGatewayConfigError:
        raise
    except (KeyError, TypeError, ValueError):
        if version == 2:
            raise AlertRecipientsError("invalid alert recipients") from None
        raise

    return ApplicationConfig(**settings, cooldown=alerts.get("cooldown", 60),
                             grace_period=alerts.get("grace_period", 0), destinations=destinations)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНАЯ ФУНКЦИЯ : Независимые каналы по явным настройкам или списку имён
#------------------------------------------------------------------------------------------------------------------
def _alert_recipients(
    value: object,
    version: int,
    notification_config: Path | None,
    ) -> tuple[Destination, ...]:

    """
    Build bounded direct channels for the deployment's operator notifications.

    :param value: Explicit list of recipients or a schema 2 reference object.
    :type value: object

    :param version: Deployment JSON schema version.
    :type version: int

    :param notification_config: Notification gateway JSON path, if configured.
    :type notification_config: Path | None

    :return: Separate lazy destinations sharing no runtime queues with the notification listener.
    :rtype: tuple[Destination, ...]
    """

    # value — полные настройки либо явный список имён, ограниченный восемью адресатами.
    # version — ссылки разрешены с версии 2.
    # notification_config — при прямой записи компонент уведомлений может отсутствовать.

    if type(value) is list and len(value) <= 8:
        destinations = tuple(_destination(item, version) for item in value)
    elif version == 2 and type(value) is dict and notification_config is not None:
        if set(value) - {"from_notification_gateway", "display_mode"}:
            raise ValueError("invalid alert recipient reference")
        names = value.get("from_notification_gateway")
        mode = value.get("display_mode")
        if (type(names) is not list or not 1 <= len(names) <= 8
                or any(type(name) is not str or not name for name in names) or len(set(names)) != len(names)
                or (mode is not None and mode not in ("full", "compact", "text"))):
            raise ValueError("invalid alert recipient reference")
        destinations = load_operator_recipients(notification_config, tuple(names), mode)
    else:
        raise ValueError("invalid alert recipients")

    return tuple(replace(item, outstanding_capacity=16) for item in destinations)
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Ошибка выбора получателей служебных оповещений
#------------------------------------------------------------------------------------------------------------------
class AlertRecipientsError(ValueError):
    """
    Mark the operator-recipient section without exposing configured names or credentials.
    """
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Ограничение повторов и доставка служебных сообщений
#------------------------------------------------------------------------------------------------------------------
class OperatorAlerts:
    """
    Coalesce component transitions and use an independent bounded notification runtime.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        config: ApplicationConfig,
        ) -> None:

        """
        Retain lazy channels and fixed-size transition state without network access.

        :param config: Application settings with explicitly configured operator recipients.
        :type config: ApplicationConfig
        """

        # config — отдельные назначения владельца, не все чаты приложений автоматически.

        self.config = config
        self.logger = logging.Logger("remote_watch.gateway_operator", logging.INFO)
        self.logger.propagate = False
        self.logger.addHandler(logging.NullHandler())
        self.watcher = None
        self._seen: dict[str, tuple] = {}
        self._pending: dict[str, tuple] = {}
        self._sent: dict[str, float] = {}
        self._troubled: set[str] = set()
        self._since: dict[str, float] = {}
        self._announced: set[str] = set()
        self._start_notified = False
        self._stop_notified = False
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Подготовка ресурсов и запуск фоновой работы
    #--------------------------------------------------------------------------------------------------------------
    async def start(
        self,
        ) -> None:

        """
        Start direct outbound-only channels when recipients are explicitly configured.
        """

        if not self.config.destinations:
            return

        identity = Identity(service="gateway-server", environment="operations", region="local",
                            host="gateway", instance_id="manager")
        route = Route(destination_ids=tuple(item.destination_id for item in self.config.destinations),
                      min_level=logging.INFO)
        self.watcher = RemoteWatcher(WatcherConfig(identity=identity, destinations=self.config.destinations,
                                                  routes=(route,), runtime=RuntimeConfig(shutdown_timeout=2)),
                                     logger=self.logger)
        await self.watcher.astart()
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Учёт сбоя или восстановления с ограничением повторов
    #--------------------------------------------------------------------------------------------------------------
    def observe(
        self,
        name: str,
        state: str,
        reason: str | None,
        now: float,
        *,
        sources: list | None = None,
        source_labels: list[str] | None = None,
        ) -> None:

        """
        Keep only the latest transition per fixed component and rate-limit sends.

        :param name: Fixed component label assigned by the supervisor.
        :type name: str


        :param state: Sanitized lifecycle state.
        :type state: str


        :param reason: Sanitized diagnostic code or None.
        :type reason: str | None


        :param now: Manager monotonic observation time.
        :type now: float

        :param sources: Optional bounded source diagnostics from the current child heartbeat.
        :type sources: list | None

        :param source_labels: Optional configured identifiers for the same source snapshot.
        :type source_labels: list[str] | None
        """

        # name/state/reason — не содержимое провайдера; now задаёт cooldown без UTC VM.
        # sources — повторная проверка не позволяет передать приватные поля в formatter.
        # source_labels — только source_id, взятые из того же heartbeat, что и ошибки.

        if name not in {"notifications", "commands", "caddy", "manager"}:
            return

        if state not in STATES or (reason is not None and reason not in REASONS):
            return

        try:
            details = validate_source_health([] if sources is None else sources)
            labels = None if source_labels is None else validate_source_labels(source_labels, len(details))
        except (ValueError, TypeError):
            return

        # Счётчики попыток не меняют подпись инцидента и не порождают поток одинаковых сообщений.
        active = [{key: item[key] for key in ("index", "provider", "ready", "receive", "reply")}
                  for item in details]
        current = (state, reason, json.dumps(active, sort_keys=True), labels)
        if self._seen.get(name) != current:
            self._seen[name] = current
            if state in {"failed", "degraded", "restarting"}:
                self._troubled.add(name)
                self._since.setdefault(name, now)
                self._pending[name] = (state, reason, details, None, labels)
            elif state == "ready" and name in self._troubled and name in self._announced:
                duration = min(2**63 - 1, int(max(0, now - self._since.get(name, now))))
                self._pending[name] = (state, reason, [], duration, None)
            else:
                self._pending.pop(name, None)
                if state == "ready":
                    self._troubled.discard(name)
                    self._since.pop(name, None)

        # Выдержка касается только сообщения владельцу. Готовность, журнал и запрет
        # команд без доверенного времени меняются сразу. Смена временной причины
        # не начинает ожидание заново; восстановление до порога остаётся только в логе.
        transient = name == "commands" and state == "degraded" and reason in {
            "time_unavailable", "source_unavailable"}
        if transient and now - self._since.get(name, now) < self.config.grace_period:
            return

        if name in self._pending and now - self._sent.get(name, -float("inf")) >= self.config.cooldown:
            state, reason, details, duration, labels = self._pending.pop(name)
            self._sent[name] = now
            if state == "ready":
                self._troubled.discard(name)
                self._since.pop(name, None)
                self._announced.discard(name)
            else:
                self._announced.add(name)
            self.logger.log(logging.INFO if state == "ready" else logging.ERROR,
                            operator_notice(name, state, reason, sources=details, duration=duration,
                                            source_labels=labels))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Одно сообщение после готовности компонентов
    #--------------------------------------------------------------------------------------------------------------
    def notify_started(
        self,
        *,
        degraded: bool,
        ) -> None:

        """
        Queue one startup notice through the configured bounded direct destinations.

        :param degraded: Whether the manager is serving with a reported degradation.
        :type degraded: bool
        """

        # degraded — указываем состояние на момент успешного запуска.

        if self._start_notified:
            return

        # Служебное сообщение о запуске отправляется сразу, независимо от выдержки отказов.
        self._start_notified = True
        message = "Remote Watch gateway\nGateway server has started."
        if degraded:
            message += "\nGateway status: degraded."

        self.logger.info(message)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Одно сообщение о плановой остановке без выдержки
    #--------------------------------------------------------------------------------------------------------------
    def notify_stopping(
        self,
        ) -> None:

        """
        Queue one planned-stop notice through the existing bounded direct destinations.
        """

        if self._stop_notified:
            return

        # Сообщение ставится в очередь до остановки компонентов. Оно не ждёт
        # cooldown/grace_period и не обещает успешного завершения всей остановки.

        self._stop_notified = True
        self.logger.info(operator_notice("manager", "stopping", None, sources=[]))
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Освобождение только собственных ресурсов
    #--------------------------------------------------------------------------------------------------------------
    async def close(
        self,
        ) -> None:

        """
        Close the bounded outbound runtime without depending on a child gateway.
        """

        if self.watcher is not None:
            await self.watcher.astop()
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Счётчики попыток доставки служебных оповещений
    #--------------------------------------------------------------------------------------------------------------
    def stats(
        self,
        ) -> dict[str, int]:

        """
        Expose cumulative direct-alert delivery counters without claiming phone receipt.

        :return: Fixed aggregate counters, empty when alerts are disabled.
        :rtype: dict[str, int]
        """

        if self.watcher is None:
            return {}

        snapshot = self.watcher.runtime.stats()
        return {name: getattr(snapshot, name) for name in (
            "attempts", "accepted", "failed_attempts", "unknown_attempts", "expired", "destination_overflow")}
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Назначение модуля
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль application не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
