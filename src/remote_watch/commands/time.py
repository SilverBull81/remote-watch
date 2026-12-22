# Проверка возраста команд по достоверному времени без зависимости от часов VM.
#
# Version 1.0.6
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> TimeUnavailable: Отказ при отсутствии достоверного времени
#    Конструктор:
#    -> __init__(): Сохранение только безопасной категории и числовых кодов.
#
# -> TimeSample: Границы UTC в момент получения показания
#    Специальные методы:
#    -> __post_init__(): Проверка типов и согласованности полей
#
# -> TimeSource: Контракт источника достоверного времени
#    Интерфейс:
#    -> sample(): Получение одного показания времени
#
# -> FreshnessPolicy: Ограничения возраста и точности времени
#    Специальные методы:
#    -> __post_init__(): Проверка типов и согласованности полей
#
# -> FreshnessReason: Причина отказа до принятия команды
#
# -> FreshnessDecision: Результат проверки возраста команды
#    Специальные методы:
#    -> __post_init__(): Проверка типов и согласованности полей
#
# -> TrustedClock: Локальный отсчёт времени на основе доверенного источника
#    Конструктор:
#    -> __init__(): Недоступное начальное состояние оценки UTC
#    Интерфейс:
#    -> install(): Проверка и установка нового показания
#    -> refresh(): Явное обновление времени из источника
#    -> bounds(): Текущий интервал UTC с учётом дрейфа
#    -> check(): Проверка отметки сообщения и оставшегося срока


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic
from typing import Protocol

from remote_watch._validation import require_int, require_number
from remote_watch.commands.protocol import MAX_COMMAND_SECONDS
from remote_watch.commands.state import CommandDeadline

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Отказ при отсутствии достоверного времени
#------------------------------------------------------------------------------------------------------------------
class TimeUnavailable(RuntimeError):
    """
    Report unavailable trusted time without exposing provider details.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        message: str = "trusted time unavailable",
        *,
        reason: str = "source_failed",
        transient: bool = False,
        http_status: int | None = None,
        verify_code: int | None = None,
        ) -> None:

        """
        Retain fixed diagnostics without preserving an exception message from a provider.

        :param message: Compatibility argument; its contents are deliberately discarded.
        :type message: str

        :param reason: Allowlisted failure category.
        :type reason: str

        :param transient: Whether a still-valid previous anchor may survive this failure.
        :type transient: bool

        :param http_status: Numeric HTTP status, if known.
        :type http_status: int | None

        :param verify_code: Numeric certificate verification code, if known.
        :type verify_code: int | None
        """

        # message — произвольный текст никогда не попадает в диагностику.
        # reason — только заранее известная категория отказа.
        # transient — разрешает сохранить показание, но не продлевает его срок.
        # http_status — код ответа без заголовков и тела.
        # verify_code — код проверки сертификата без имени сервера.

        allowed = {"source_failed", "timeout", "dns", "connect", "tls_certificate", "tls",
                   "http_status", "invalid_response", "uncertainty", "source_conflict", "busy"}
        self.reason = reason if type(reason) is str and reason in allowed else "source_failed"
        self.transient = transient is True
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
        self.verify_code = verify_code if type(verify_code) is int and 0 <= verify_code <= 1000 else None
        super().__init__("trusted time unavailable")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Границы UTC в момент получения показания
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class TimeSample:
    """
    Bound UTC at one local monotonic instant; never persist this anchor.

    :param lower_utc: Earliest UTC instant allowed by the trusted sample.
    :type lower_utc: float

    :param upper_utc: Latest UTC instant allowed by sample accuracy and response delay.
    :type upper_utc: float

    :param observed_at: Local monotonic time at which the trusted sample was observed.
    :type observed_at: float
    """

    lower_utc: float        # Нижняя граница UTC при получении ответа, секунды Unix.
    upper_utc: float        # Верхняя граница с учётом погрешности и задержки ответа.
    observed_at: float      # Момент получения на локальных монотонных часах.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка типов и согласованности полей
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Validate finite ordered bounds.
        """

        for value in (self.lower_utc, self.upper_utc, self.observed_at):
            require_number(value, "time sample", allow_zero=True)

        if self.lower_utc > self.upper_utc:
            raise ValueError("invalid time sample")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Контракт источника достоверного времени
#------------------------------------------------------------------------------------------------------------------
class TimeSource(Protocol):
    """
    Provide a fresh authenticated UTC interval in the caller's monotonic domain.
    """

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Получение одного показания времени
    #--------------------------------------------------------------------------------------------------------------
    async def sample(
        self,
        ) -> TimeSample:

        """
        Obtain a bounded fresh sample or raise TimeUnavailable.

        :return: UTC bounds associated with a local monotonic observation.
        :rtype: TimeSample
        """

        ...
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Ограничения возраста и точности времени
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class FreshnessPolicy:
    """
    Limit message age and uncertainty independently of VM wall clocks.

    :param max_age: Maximum accepted command age, in seconds.
    :type max_age: float

    :param sample_ttl: Maximum trusted-time sample lifetime, in seconds.
    :type sample_ttl: float

    :param max_uncertainty: Maximum accepted trusted-time uncertainty, in seconds.
    :type max_uncertainty: float

    :param drift_ppm: Maximum assumed monotonic clock drift in parts per million.
    :type drift_ppm: float

    :param future_tolerance: Allowed provider timestamp uncertainty in the future, in seconds.
    :type future_tolerance: float
    """

    max_age: float = 120.0              # Предельный возраст команды по времени провайдера.
    sample_ttl: float = 300.0           # Срок использования показания источника времени.
    max_uncertainty: float = 5.0        # Допустимая ширина интервала UTC, секунды.
    drift_ppm: float = 100.0            # Верхняя оценка дрейфа локального отсчёта.
    future_tolerance: float = 2.0       # Малый допуск точности отметки провайдера.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка типов и согласованности полей
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Reject unbounded policies and bool-as-number values.
        """

        for value in (self.max_age, self.sample_ttl, self.max_uncertainty):
            require_number(value, "freshness policy")

        require_number(self.drift_ppm, "drift_ppm", allow_zero=True)
        require_number(self.future_tolerance, "future_tolerance", allow_zero=True)
        if (self.max_age > MAX_COMMAND_SECONDS or self.sample_ttl > 3600
                or self.max_uncertainty > 10 or self.drift_ppm > 1000 or self.future_tolerance > 5):
            raise ValueError("freshness policy exceeds limits")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Причина отказа до принятия команды
#------------------------------------------------------------------------------------------------------------------
class FreshnessReason(str, Enum):
    """
    Describe a bounded reason for refusing a command before admission.
    """

    TIME_UNAVAILABLE = "time_unavailable"
    TOO_OLD = "too_old"
    FUTURE = "future"
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Результат проверки возраста команды
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class FreshnessDecision:
    """
    Carry a local admission deadline or a fixed rejection reason.

    :param deadline: Locally enforced command deadline.
    :type deadline: CommandDeadline | None

    :param reason: Fixed decision or failure reason without private exception text.
    :type reason: FreshnessReason | None
    """

    deadline: CommandDeadline | None    # Остаток исходного срока; None означает отказ.
    reason: FreshnessReason | None      # Причина отказа; None означает свежую команду.

    #--------------------------------------------------------------------------------------------------------------
    # СПЕЦИАЛЬНЫЙ МЕТОД : Проверка типов и согласованности полей
    #--------------------------------------------------------------------------------------------------------------
    def __post_init__(
        self,
        ) -> None:

        """
        Keep acceptance and rejection mutually exclusive.
        """

        if self.deadline is not None and type(self.deadline) is not CommandDeadline:
            raise TypeError("invalid freshness deadline")

        if self.reason is not None and type(self.reason) is not FreshnessReason:
            raise TypeError("invalid freshness reason")

        if (self.deadline is None) == (self.reason is None):
            raise ValueError("invalid freshness decision")
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Локальный отсчёт времени на основе доверенного источника
#------------------------------------------------------------------------------------------------------------------
class TrustedClock:
    """
    Maintain bounded UTC estimates without reading or setting the system UTC clock.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        policy: FreshnessPolicy = FreshnessPolicy(),
        *,
        clock: Callable[[], float] = monotonic,
        ) -> None:

        """
        Keep an initially unavailable process-local time estimate.

        :param policy: Freshness limits and drift bound.
        :type policy: FreshnessPolicy

        :param clock: Local monotonic clock, injectable for deterministic tests.
        :type clock: Callable[[], float]
        """

        # policy — ограничения возраста команды и погрешности времени.
        # clock — локальный монотонный отсчёт времени.

        if type(policy) is not FreshnessPolicy or not callable(clock):
            raise TypeError("invalid trusted clock configuration")

        self.policy = policy
        self._clock = clock
        self._sample: TimeSample | None = None
        self._last: float | None = None
        self.unavailable_reason: str | None = "missing_sample"
        self.refresh_error: str | None = None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Проверка и установка нового показания
    #--------------------------------------------------------------------------------------------------------------
    def install(
        self,
        sample: TimeSample,
        ) -> None:

        """
        Install only a currently usable sample from a trusted source.

        :param sample: Authenticated UTC interval at its local receipt time.
        :type sample: TimeSample
        """

        # sample — доверенное показание и момент его получения.

        self._sample = None
        self.unavailable_reason = "invalid_sample"
        if type(sample) is not TimeSample:
            raise TypeError("invalid time sample type")

        now = self._clock()
        require_number(now, "monotonic time", allow_zero=True)

        # Сначала снимаем прежнее доверие. Ошибочное обновление не должно
        # незаметно оставить действующим старое показание.
        self._sample = None
        self._last = now
        elapsed = now - sample.observed_at
        width = sample.upper_utc - sample.lower_utc + 2 * max(0, elapsed) * self.policy.drift_ppm / 1e6
        if elapsed < 0 or elapsed >= self.policy.sample_ttl or width > self.policy.max_uncertainty:
            self.unavailable_reason = ("clock_rollback" if elapsed < 0 else "sample_expired"
                                       if elapsed >= self.policy.sample_ttl else "uncertainty")
            raise TimeUnavailable("trusted time unavailable")

        self._sample = sample
        self.unavailable_reason = None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Явное обновление времени из источника
    #--------------------------------------------------------------------------------------------------------------
    async def refresh(
        self,
        source: TimeSource,
        ) -> None:

        """
        Retain a valid anchor only after a classified transient failure, without extending its life.

        :param source: Explicit trusted time provider.
        :type source: TimeSource
        """

        # source — явно выбранный источник времени.

        # Пока запрос идёт, bounds продолжает проверять TTL/дрейф прежнего
        # показания. Сам старт штатного refresh не означает утрату доверия.

        try:
            sample = await source.sample()
        except asyncio.CancelledError:
            self.refresh_error = "refresh_cancelled"
            try:
                self.bounds()
            except TimeUnavailable:
                self.unavailable_reason = "refresh_cancelled"
            raise
        except Exception as error:
            self.refresh_error = error.reason if isinstance(error, TimeUnavailable) else "source_failed"
            if isinstance(error, TimeUnavailable) and error.transient:
                try:
                    self.bounds()
                except TimeUnavailable:
                    self.unavailable_reason = "source_failed"
            else:
                self._sample = None
                self.unavailable_reason = "source_failed"
            raise TimeUnavailable(reason=self.refresh_error) from None

        # Подмена происходит без await; ошибочный ответ снимает старое доверие.
        try:
            self.install(sample)
            self.refresh_error = None
        except (TypeError, ValueError, TimeUnavailable):
            self.refresh_error = self.unavailable_reason
            raise TimeUnavailable("trusted time unavailable") from None
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Текущий интервал UTC с учётом дрейфа
    #--------------------------------------------------------------------------------------------------------------
    def bounds(
        self,
        ) -> TimeSample:

        """
        Return conservative current bounds or invalidate an expired estimate.

        :return: UTC bounds associated with a local monotonic observation.
        :rtype: TimeSample
        """

        now = self._clock()
        require_number(now, "monotonic time", allow_zero=True)
        sample = self._sample
        if self._last is not None and now < self._last:
            self._sample = None
            self.unavailable_reason = "clock_rollback"

        self._last = now
        if self._sample is None or sample is None:
            raise TimeUnavailable("trusted time unavailable")

        elapsed = now - sample.observed_at
        drift = elapsed * self.policy.drift_ppm / 1e6
        lower, upper = sample.lower_utc + elapsed - drift, sample.upper_utc + elapsed + drift
        if elapsed < 0 or elapsed >= self.policy.sample_ttl or upper - lower > self.policy.max_uncertainty:
            self._sample = None
            self.unavailable_reason = ("clock_rollback" if elapsed < 0 else "sample_expired"
                                       if elapsed >= self.policy.sample_ttl else "uncertainty")
            raise TimeUnavailable("trusted time unavailable")

        return TimeSample(lower_utc=lower, upper_utc=upper, observed_at=now)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Проверка отметки сообщения и оставшегося срока
    #--------------------------------------------------------------------------------------------------------------
    def check(
        self,
        message_date: int,
        hub_epoch: str,
        ) -> FreshnessDecision:

        """
        Check provider seconds and preserve only the remaining original lifetime.

        :param message_date: Provider-assigned Unix timestamp in whole seconds.
        :type message_date: int

        :param hub_epoch: Current hub incarnation identifier.
        :type hub_epoch: str

        :return: Remaining command lifetime or a fixed rejection reason.
        :rtype: FreshnessDecision
        """

        # message_date — целочисленная отметка сообщения провайдера.
        # hub_epoch — идентификатор запуска hub.

        require_int(message_date, "message_date")
        try:
            sample = self.bounds()
        except TimeUnavailable:
            return FreshnessDecision(deadline=None, reason=FreshnessReason.TIME_UNAVAILABLE)

        # Для возраста берём наиболее позднее возможное текущее время.
        # Округление message.date вниз до секунды только сокращает допустимый срок.
        if message_date > sample.lower_utc + self.policy.future_tolerance:
            return FreshnessDecision(deadline=None, reason=FreshnessReason.FUTURE)

        remaining = self.policy.max_age - max(0.0, sample.upper_utc - message_date)
        if remaining <= 0:
            return FreshnessDecision(deadline=None, reason=FreshnessReason.TOO_OLD)

        deadline = CommandDeadline.from_response(remaining, sample.observed_at, sample.observed_at, hub_epoch)
        return FreshnessDecision(deadline=deadline, reason=None)
    #--------------------------------------------------------------------------------------------------------------
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль remote_watch.commands.time не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
