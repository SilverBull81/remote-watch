# Текущее состояние командного клиента и ограниченная история отказов.
#
# Version 1.0.7
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261222-114826
#
# Классы:
# -> StageHealth: Ошибка одного этапа и счётчики восстановления
#
# -> CommandHealth: Согласованное состояние четырёх этапов без сетевых обращений
#
# -> HealthState: Потокобезопасное накопление наблюдений клиента
#    Конструктор:
#    -> __init__(): Исходное состояние клиента до регистрации
#    Интерфейс:
#    -> snapshot(): Чтение состояния без изменения истории
#    -> lease(): Установка проверенного срока регистрации
#    -> recovery(): Состояние восстановления без стирания истории отказов
#    -> close(): Отметка начала остановки
#    -> pending(): Отметка неподтверждённых результатов
#    -> failure(): Учёт одного отказа без повторного счёта при передаче исключения
#    -> success(): Восстановление только соответствующего этапа
#
# Функции:
# -> observe(): Наблюдение асинхронной операции без изменения её результата
#    Вложенные объявления:
#    -> decorate(): Сохранение сигнатуры наблюдаемого метода
#       Вложенные объявления:
#       -> observed(): Учёт отказа или успешного окончания операции


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any
from weakref import ref

from remote_watch.commands.transport import CommandError

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КОНСТАНТЫ
#******************************************************************************************************************

_attempt: ContextVar[tuple[ref | None, object] | None] = ContextVar("command_health_attempt", default=None)
_STAGES = ("poll", "heartbeat", "storage", "result")
_TRANSIENT = frozenset({"busy", "unavailable", "capacity"})

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# КЛАССЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Ошибка одного этапа и счётчики восстановления
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class StageHealth:
    """
    Separate the active failure from cumulative incident counters.

    :param current_error: Current failure, or None after recovery.
    :type current_error: str | None

    :param http_status: Observed HTTP status, or None when no valid status was received.
    :type http_status: int | None

    :param error_kind: Safe local transport error category, or None.
    :type error_kind: str | None

    :param verify_code: OpenSSL certificate verification code, or None.
    :type verify_code: int | None

    :param tls_reason: Allowlisted TLS failure reason without server addresses or exception text.
    :type tls_reason: str | None

    :param busy_reason: Allowlisted reason for current storage contention, or None.
    :type busy_reason: str | None

    :param failures: Cumulative observed failures at this stage.
    :type failures: int

    :param transient_failures: Number of temporary busy, unavailable or capacity failures, including retries.
    :type transient_failures: int

    :param recoveries: Number of observed transitions from failure to successful operation.
    :type recoveries: int
    """

    current_error: str | None = None     # Текущая ошибка; None после успешного восстановления.
    http_status: int | None = None       # HTTP-статус текущего отказа, если он был получен.
    error_kind: str | None = None        # Безопасная категория TLS; None для прочих отказов.
    verify_code: int | None = None       # Числовой код проверки сертификата OpenSSL.
    tls_reason: str | None = None        # Фиксированная причина TLS без адресов и текста сервера.
    busy_reason: str | None = None       # Точная фиксированная причина текущей занятости.
    failures: int = 0                    # Все наблюдавшиеся отказы этого этапа.
    transient_failures: int = 0          # Временные busy/unavailable/capacity, включая повторы.
    recoveries: int = 0                  # Переходы от временного отказа к успешной операции.
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Согласованное состояние четырёх этапов без сетевых обращений
#------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True, kw_only=True)
class CommandHealth:
    """
    Expose observed readiness independently of callback progress and incident history.

    :param ready: Current observed readiness, independently of historical failures.
    :type ready: bool

    :param closed: Whether this component has stopped admitting new work.
    :type closed: bool

    :param session_valid: Whether the authenticated session is still valid on local monotonic time.
    :type session_valid: bool

    :param has_pending_results: Whether results remain unacknowledged or that check is unresolved.
    :type has_pending_results: bool

    :param last_error: Last historical error; successful recovery does not erase it.
    :type last_error: str | None

    :param last_error_stage: Stage that recorded the last historical error, or None.
    :type last_error_stage: str | None

    :param poll: Current poll-stage health.
    :type poll: StageHealth

    :param heartbeat: Session heartbeat health independently of polling and callbacks.
    :type heartbeat: StageHealth

    :param storage: Current local journal operation health.
    :type storage: StageHealth

    :param result: Durable command result or current result-delivery health.
    :type result: StageHealth

    :param connection_state: Starting, connected, reconnecting, blocked or closed client state.
    :type connection_state: str

    :param reconnect_reason: Fixed reason for recovery waiting or blocking, or None.
    :type reconnect_reason: str | None

    :param reconnect_attempts: Number of automatic recovery attempts, including unsuccessful ones.
    :type reconnect_attempts: int

    :param reconnects: Number of sessions successfully replaced by this client process.
    :type reconnects: int

    :param operator_action_required: Whether an unresolved outcome requires explicit operator review.
    :type operator_action_required: bool

    :param recovery_hint: Safe operator guidance retained after close, or None.
    :type recovery_hint: str | None
    """

    ready: bool                         # Все этапы исправны, сессия действует, результат доставлен.
    closed: bool                        # Началась остановка принадлежащих клиенту ресурсов.
    session_valid: bool                 # Проверенная сессия ещё действует на монотонных часах.
    has_pending_results: bool           # Есть неподтверждённый результат либо его проверка не завершена.
    last_error: str | None              # Последний отказ в истории; после восстановления сохраняется.
    last_error_stage: str | None        # Этап последнего отказа; None до первого инцидента.
    poll: StageHealth                   # Опрос/получение разрешения на команду.
    heartbeat: StageHealth              # Подтверждение и продление регистрации.
    storage: StageHealth                # Завершение операций локального журнала.
    result: StageHealth                 # Передача результата и получение устойчивой квитанции.
    connection_state: str = "starting"  # Состояние: starting/connected/reconnecting/blocked/closed.
    reconnect_reason: str | None = None  # Фиксированная причина ожидания или блокировки.
    reconnect_attempts: int = 0         # Число попыток восстановления, включая неудачные.
    reconnects: int = 0                 # Число успешно заменённых сессий этого процесса.
    operator_action_required: bool = False  # Нужна сверка журналов; обычный reconnect не поможет.
    recovery_hint: str | None = None    # Фиксированная подсказка, сохраняемая после close.
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# КЛАСС : Потокобезопасное накопление наблюдений клиента
#------------------------------------------------------------------------------------------------------------------
class HealthState:
    """
    Retain a fixed number of immutable stage snapshots under one local lock.
    """

    #--------------------------------------------------------------------------------------------------------------
    # КОНСТРУКТОР
    #--------------------------------------------------------------------------------------------------------------
    def __init__(
        self,
        ) -> None:

        """
        Initialize inactive readiness without threads or external resources.
        """

        self._lock = threading.Lock()
        self._stages = {stage: StageHealth() for stage in _STAGES}
        self._expires = 0.0
        self._closed = False
        self._fenced = False
        self._pending = True
        self._last_error: str | None = None
        self._last_stage: str | None = None
        self._connection = "starting"
        self._reconnect_reason: str | None = None
        self._reconnect_attempts = 0
        self._reconnects = 0
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Чтение состояния без изменения истории
    #--------------------------------------------------------------------------------------------------------------
    def snapshot(
        self,
        now: float,
        floor: float,
        ) -> CommandHealth:

        """
        Read immutable observations using the client's monotonic time domain.

        :param now: Current monotonic reading; invalid readings prohibit readiness.
        :type now: float

        :param floor: Most recent validated client clock reading.
        :type floor: float

        :return: A coherent snapshot without polling, storage or recovery side effects.
        :rtype: CommandHealth
        """

        # now/floor — только показания часов; чтение статистики не продлевает сессию.

        with self._lock:
            valid = (math.isfinite(now) and floor <= now < self._expires
                     and not self._closed and not self._fenced)
            ready = (valid and self._connection == "connected" and not self._pending
                     and all(s.current_error is None for s in self._stages.values()))
            # Конфликт виден сразу при передаче результата, а не только после
            # следующего heartbeat; close сохраняет его для мониторинга приложения.
            review = (self._reconnect_reason in ("unknown_execution", "unresolved_results", "outcome_conflict")
                      or self._stages["result"].current_error == "outcome_conflict")
            return CommandHealth(ready=ready, closed=self._closed, session_valid=valid,
                has_pending_results=self._pending, last_error=self._last_error,
                last_error_stage=self._last_stage, connection_state=self._connection,
                reconnect_reason=self._reconnect_reason, reconnect_attempts=self._reconnect_attempts,
                reconnects=self._reconnects,
                operator_action_required=review,
                recovery_hint="review_command_journal" if review else None,
                **self._stages)
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Установка проверенного срока регистрации
    #--------------------------------------------------------------------------------------------------------------
    def lease(
        self,
        expires: float,
        ) -> None:

        """
        Retain only a fully validated lease deadline without clearing other stages.

        :param expires: Deadline in the client's monotonic time domain.
        :type expires: float
        """

        # expires — проверенный срок; ранее потерянная сессия не возрождается.

        with self._lock:
            self._expires = expires
            if self._connection == "starting":
                self._connection = "connected"
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Состояние восстановления без стирания истории отказов
    #--------------------------------------------------------------------------------------------------------------
    def recovery(
        self,
        state: str,
        reason: str | None = None,
        *,
        attempt: bool = False,
        ) -> None:

        """
        Record bounded recovery observations and clear only obsolete session fencing.

        :param state: Library-controlled connection state.
        :type state: str

        :param reason: Fixed local reason without external values.
        :type reason: str | None

        :param attempt: Whether a new recovery pass has begun.
        :type attempt: bool
        """

        # attempt — попытка передачи результата, для которой сохраняется безопасная диагностика.


        # state/reason — только фиксированные значения; токены и ответы сервера сюда не попадают.

        with self._lock:
            if self._closed:
                return
            self._reconnect_attempts += int(attempt)
            if state == "connected" and self._connection == "reconnecting":
                self._reconnects += 1
                self._fenced = False
                # Новый handshake снимает старый stale_session, но не маскирует ошибки
                # хранения/доставки. Их сбрасывают только соответствующие успешные операции.
                for stage in ("poll", "heartbeat"):
                    old = self._stages[stage]
                    if (old.current_error == "stale_session" or
                            old.current_error == "closed" and old.http_status == 503 or
                            stage == "heartbeat" and old.current_error == "conflict"):
                        self._stages[stage] = replace(old, current_error=None, http_status=None,
                                                     recoveries=old.recoveries + 1)
            elif state in ("reconnecting", "blocked"):
                self._fenced = True
            self._connection = state
            self._reconnect_reason = reason
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Отметка начала остановки
    #--------------------------------------------------------------------------------------------------------------
    def close(
        self,
        ) -> None:

        """
        Withdraw readiness immediately while retaining all incident counters.
        """

        with self._lock:
            self._closed = True
            self._connection = "closed"
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Отметка неподтверждённых результатов
    #--------------------------------------------------------------------------------------------------------------
    def pending(
        self,
        value: bool,
        ) -> None:

        """
        Retain whether durable result acknowledgement remains unresolved.

        :param value: True until a journal check proves no current-session result remains.
        :type value: bool
        """

        # value — False устанавливается по журналу, а не по успеху callback/HTTP запроса.

        with self._lock:
            self._pending = value
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Учёт одного отказа без повторного счёта при передаче исключения
    #--------------------------------------------------------------------------------------------------------------
    def failure(
        self,
        stage: str,
        error: CommandError,
        attempt: object,
        ) -> None:

        """
        Attribute a failure to its innermost observed stage exactly once per attempt.

        :param stage: Fixed stage name controlled by library code.
        :type stage: str

        :param error: Safe public failure without exception text.
        :type error: CommandError

        :param attempt: Local identity shared by nested operations in one attempt.
        :type attempt: object
        """

        # stage/error/attempt — этап, безопасный код и метка одного прохода вызова.
        # Повтор того же объекта ошибки в следующем запросе считается новым отказом.

        if getattr(error, "_health_observation", None) == (self, attempt):
            return

        error._health_observation = (self, attempt)
        with self._lock:
            previous = self._stages[stage]
            self._stages[stage] = replace(previous, current_error=error.code, http_status=error.http_status,
                error_kind=error.error_kind, verify_code=error.verify_code, tls_reason=error.tls_reason,
                busy_reason=error.busy_reason,
                failures=previous.failures + 1,
                transient_failures=previous.transient_failures + int(error.code in _TRANSIENT))
            self._last_error = error.code
            self._last_stage = stage
            if error.code in {"stale_session", "closed"}:
                self._fenced = True
    #--------------------------------------------------------------------------------------------------------------

    #--------------------------------------------------------------------------------------------------------------
    # ИНТЕРФЕЙС : Восстановление только соответствующего этапа
    #--------------------------------------------------------------------------------------------------------------
    def success(
        self,
        stage: str,
        ) -> None:

        """
        Clear a transient failure only after the matching stage completes successfully.

        :param stage: Fixed stage name controlled by library code.
        :type stage: str
        """

        # stage — только успешно завершившийся этап; история последнего отказа сохраняется.

        with self._lock:
            previous = self._stages[stage]
            if stage == "result" and self._pending:
                return
            if previous.current_error in _TRANSIENT or (stage == "result"
                    and (previous.current_error == "stale_session" or
                         previous.current_error == "closed" and previous.http_status == 503)
                    and not self._pending):
                self._stages[stage] = replace(previous, current_error=None, http_status=None,
                                            error_kind=None, verify_code=None, tls_reason=None, busy_reason=None,
                                            recoveries=previous.recoveries + 1)
    #--------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Наблюдение асинхронной операции без изменения её результата
#------------------------------------------------------------------------------------------------------------------
def observe(
    stage: str,
    ) -> Callable:

    """
    Observe nested client operations while preserving their existing exception semantics.

    :param stage: Library-controlled stage name.
    :type stage: str

    :return: Decorator for asynchronous methods on an object owning HealthState.
    :rtype: Callable
    """

    # stage — этап метода; вложенное storage/result получает приоритет при отказе.

    #--------------------------------------------------------------------------------------------------------------
    # ФУНКЦИЯ : Сохранение сигнатуры наблюдаемого метода
    #--------------------------------------------------------------------------------------------------------------
    def decorate(
        function: Callable,
        ) -> Callable:

        """
        Preserve the wrapped public interface.

        :param function: Asynchronous client operation.
        :type function: Callable

        :return: Instrumented operation with the original metadata.
        :rtype: Callable
        """

        # function — исходная операция; наблюдение не меняет её правила повторов.

        #----------------------------------------------------------------------------------------------------------
        # ФУНКЦИЯ : Учёт отказа или успешного окончания операции
        #----------------------------------------------------------------------------------------------------------
        @wraps(function)
        async def observed(
            self: Any,
            *args: Any,
            **kwargs: Any,
            ) -> Any:

            """
            Record one stage outcome without treating cancellation as recovery.

            :param self: Client owning the health accumulator.
            :type self: Any

            :param args: Original positional arguments.
            :type args: Any

            :param kwargs: Original keyword arguments.
            :type kwargs: Any

            :return: Unchanged operation result.
            :rtype: Any
            """

            # self/args/kwargs — исходный вызов; произвольные значения не входят в статистику.

            previous = _attempt.get()
            task = asyncio.current_task()

            # Фоновый heartbeat наследует context, но не должен удерживать родительскую
            # задачу вместе с её результатом/traceback после завершения запуска.
            attempt = (previous[1] if previous is not None and previous[0] is not None
                       and previous[0]() is task else object())
            marker = _attempt.set((ref(task) if task is not None else None, attempt))
            try:
                result = await function(self, *args, **kwargs)
            except CommandError as error:
                self._health.failure(stage, error, attempt)
                raise
            except Exception as error:
                if getattr(error, "_health_observation", None) != (self._health, attempt):
                    self._health.failure(stage, CommandError("unavailable"), attempt)
                    error._health_observation = (self._health, attempt)
                raise
            else:
                self._health.success(stage)
                return result
            finally:
                _attempt.reset(marker)
        #----------------------------------------------------------------------------------------------------------

        return observed
    #--------------------------------------------------------------------------------------------------------------

    return decorate
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль health не предназначен для прямого запуска.")
#------------------------------------------------------------------------------------------------------------------
