# Проверки общей конфигурации deployment без запуска сети и рабочих журналов.
#
# Version 1.0.8
#
# Автор: Sergey Fundobny (silverbull@mail.ru) + GPT-6
#
# Дата и время последнего изменения: 261127-104936
#
# Функции:
# -> deployment(): Создание только подставных конфигов в отдельной папке
#
# Тесты:
# -> test_deployment_diagnostic_locations(): Координаты синтаксиса, неизвестных и неверно вложенных полей.
#
# -> test_foreground_control_access(): Отказ Windows-оператору при открытии служебного lock.
#
# -> test_modes_are_read_only(): Три режима без сети, секретов окружения и новых файлов
#
# -> test_invalid_deployment(): Отказ при противоречиях и неверных типах
#
# -> test_operator_recipient_references(): Явные ссылки и прямая доставка оповещений.
#
# -> test_icon_path(): Путь иконки относится к конфигу и проверяется без GUI
#
# -> test_json_failures(): Строгий ограниченный JSON и приватные сообщения
#
# -> test_managed_caddy(): Явные пути собственного Caddy без исполнения binary
#
# -> test_component_failure(): Проверка вложенного конфига и безопасная подсказка
#
# -> test_component_diagnostics(): Причина отказа связанного JSON без раскрытия его содержимого
#
# -> test_cli(): Успех, отказ и обязательность явного режима проверки
#
# -> test_typed_models(): Ограничения Python API и приватность repr


#******************************************************************************************************************
# ИМПОРТ
#******************************************************************************************************************

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from remote_watch.gateway_server import (
    CaddyConfig,
    ComponentConfig,
    DeploymentConfigError,
    LifecycleConfig,
    load_deployment_config,
)
from remote_watch.gateway_server.__main__ import main

#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ФУНКЦИИ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ФУНКЦИЯ : Создание только подставных конфигов в отдельной папке
#------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def deployment(
    tmp_path: Path,
    ) -> tuple[Path, dict[str, Any]]:

    """
    Copy public synthetic examples into a deployment with nested Unicode paths.

    :param tmp_path: Isolated temporary directory.
    :type tmp_path: Path

    :return: Deployment location and editable JSON structure.
    :rtype: tuple[Path, dict[str, Any]]
    """

    # tmp_path — сюда попадают только открытые шаблоны, никогда реальные credentials.

    directory = tmp_path / "с пробелом" / "настройки"
    directory.mkdir(parents=True)
    examples = Path(__file__).resolve().parents[2] / "docs" / "examples"
    for source, target in (("notification_gateway.example.json", "notifications.json"),
                           ("command_gateway.telegram.example.json", "commands.json")):
        (directory / target).write_bytes((examples / source).read_bytes())

    value = {"schema_version": 1, "endpoint": "https://lv.example.test:8443",
             "control_dir": "control", "log_dir": "logs",
             "notifications": {"config": "с пробелом/настройки/notifications.json", "port": 8765},
             "commands": {"config": "с пробелом/настройки/commands.json", "port": 8766}}
    return tmp_path / "deployment.json", value
#------------------------------------------------------------------------------------------------------------------


#******************************************************************************************************************
# ТЕСТЫ
#******************************************************************************************************************

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Три режима без сети, секретов окружения и новых файлов
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["notifications", "commands", "both"])
def test_modes_are_read_only(
    deployment: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    ) -> None:

    """
    Validate enabled components from another cwd without opening runtime resources.

    :param deployment: Synthetic file locations and JSON settings.
    :type deployment: tuple[Path, dict[str, Any]]

    :param monkeypatch: Scoped resource and working-directory overrides.
    :type monkeypatch: pytest.MonkeyPatch

    :param mode: Selected component combination.
    :type mode: str
    """

    # deployment — подставные настройки без рабочих данных.
    # monkeypatch — запрещает скрытые обращения к среде, сети, процессам и SQLite.
    # mode — проверяем, что отключённый компонент не требует своего файла.

    path, value = deployment
    if mode != "both":
        disabled = "commands" if mode == "notifications" else "notifications"
        (path.parent / value.pop(disabled)["config"]).unlink()

    path.write_text(json.dumps(value), encoding="utf-8")
    before = {item.relative_to(path.parent): item.read_bytes()
              for item in path.parent.rglob("*") if item.is_file()}

    with monkeypatch.context() as patch:
        patch.chdir(path.parent.parent)
        patch.setattr(os, "environ", None)
        patch.setattr(socket, "socket", Mock(side_effect=AssertionError("network opened")))
        patch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("DNS queried")))
        patch.setattr(sqlite3, "connect", Mock(side_effect=AssertionError("journal opened")))
        patch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError("process launched")))
        config = load_deployment_config(path)

    assert config.control_dir == path.parent / "control"
    for name in ("notifications", "commands"):
        component = getattr(config, name)
        if name in value:
            assert component.config == (path.parent / value[name]["config"]).resolve()
        else:
            assert component is None

    after = {item.relative_to(path.parent): item.read_bytes() for item in path.parent.rglob("*") if item.is_file()}
    assert before == after
    assert not config.control_dir.exists()
    assert not config.log_dir.exists()
    assert not list(path.parent.rglob("data"))
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Отказ при противоречиях и неверных типах
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("section", "replacement"), [
    ("schema_version", True), ("schema_version", 3), ("secret-unknown", "secret-value"),
    ("endpoint", "http://lv:8443"), ("endpoint", "https://token@lv:8443"),
    ("endpoint", "https://lv:8443/path"), ("endpoint", "https://lv:8443?token=secret-value"),
    ("endpoint", "https://lv:0"), ("endpoint", "https://lv:"), ("endpoint", "https://bad_host"),
    ("endpoint", "https://lv:8765"), ("endpoint", "https://lv\n"),
    ("endpoint", "https://lv:8443#secret-value"), ("endpoint", 42),
    ("control_dir", "logs/control"), ("control_dir", "logs"), ("control_dir", ""),
    ("notifications", None), ("notifications", {}),
    ("notifications", {"config": "missing", "port": True}),
    ("notifications", {"config": "missing", "port": 65536}),
    ("notifications", {"config": "missing", "port": 8766}),
    ("notifications", {"config": "missing", "port": 8765, "host": "0.0.0.0"}),
    ("notifications", {"config": "missing", "port": 8765, "host": "localhost"}),
    ("caddy", {"mode": "external", "config": "secret-value"}), ("caddy", {"mode": "managed"}),
    ("caddy", {"mode": "unknown"}), ("restart", {"max_restarts": 101}),
    ("restart", {"window": 1}), ("restart", {"initial_delay": True}),
    ("restart", {"max_delay": 1e300}), ("restart", {"max_restarts": -1}),
    ("lifecycle", {"heartbeat_timeout": 2}), ("lifecycle", {"heartbeat_interval": 0.01}),
    ("lifecycle", {"startup_timeout": 2}), ("lifecycle", {"kill_timeout": 0}),
    ("application", {"icon_path": ""}), ("application", {"icon_path": False}),
    ("application", {"icon_path": []}),
])
def test_invalid_deployment(
    deployment: tuple[Path, dict[str, Any]],
    section: str,
    replacement: object,
    ) -> None:

    """
    Reject conflicting settings without revealing private values in diagnostics.

    :param deployment: Synthetic deployment fixture.
    :type deployment: tuple[Path, dict[str, Any]]

    :param section: Root field to replace or add.
    :type section: str

    :param replacement: Invalid value for the selected field.
    :type replacement: object
    """

    # deployment — исходно допустимые настройки.
    # section — изменяемое поле схемы.
    # replacement — ошибка, которая не должна попасть в текст исключения.

    path, value = deployment
    value[section] = replacement
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)

    assert "secret-value" not in str(caught.value)
    assert "secret-unknown" not in str(caught.value)
    assert str(path) not in str(caught.value)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Явные ссылки и прямая доставка оповещений
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("selection", [["app2-telegram"], ["missing"], ["app1-telegram", "app1-telegram"], "all"])
def test_operator_recipient_references(
    deployment: tuple[Path, dict[str, Any]],
    selection: list[str] | str,
    ) -> None:

    """
    Resolve only listed addresses while keeping direct operator presentation independent.

    :param deployment: Synthetic manager and component files in an isolated directory.
    :type deployment: tuple[Path, dict[str, Any]]

    :param selection: Explicit recipient names or a rejected selector.
    :type selection: list[str] | str
    """

    # deployment — конфиги с несекретными адресами, без открытия провайдеров.
    # selection — допустимое имя, отсутствующее имя, повтор или строка вместо списка.

    path, raw = deployment
    raw["schema_version"] = 2
    raw["application"] = {"alerts": {"remote_recipients": {
        "from_notification_gateway": selection, "display_mode": "text"}}}
    path.write_text(json.dumps(raw), encoding="utf-8")
    if selection != ["app2-telegram"]:
        with pytest.raises(DeploymentConfigError) as caught:
            load_deployment_config(path)
        assert caught.value.field == "application.alerts.remote_recipients"
        return

    config = load_deployment_config(path)
    recipient, = config.application.destinations
    assert recipient.destination_id == "app2-telegram"
    assert recipient.mode.value == "direct" and recipient.outstanding_capacity == 16
    assert recipient.channel_factory.args[0].display_mode == "text"

    # Та же ссылка без компонента должна быть отклонена, а полная запись работает.
    del raw["notifications"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)
    assert caught.value.field == "application.alerts.remote_recipients"

    raw["application"]["alerts"]["remote_recipients"] = [{
        "name": "operator", "provider": "telegram",
        "settings": {"telegram_token_env": "SYNTHETIC_OPERATOR_TOKEN", "chat_id": "1234"},
    }]
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_deployment_config(path).application.destinations[0].destination_id == "operator"
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Путь иконки относится к конфигу и проверяется без GUI
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["default", "relative", "absolute", "missing"])
def test_icon_path(
    deployment: tuple[Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    ) -> None:

    """
    Resolve an optional icon from the deployment directory without loading optional GUI libraries.

    :param deployment: Synthetic deployment location and configuration.
    :type deployment: tuple[Path, dict[str, Any]]

    :param monkeypatch: Change cwd independently of the config location.
    :type monkeypatch: pytest.MonkeyPatch

    :param mode: Default, relative, absolute or missing icon case.
    :type mode: str
    """

    # deployment/monkeypatch — запуск из другой папки не меняет смысл ссылки.
    # mode — проверяем встроенную иконку, оба вида пути и раннюю безопасную ошибку.

    path, value = deployment
    icon = path.parent / "свой логотип.ico"
    if mode != "missing":
        icon.write_bytes(b"not decoded during config validation")

    value["application"] = {"icon_path": None if mode == "default" else
                            str(icon) if mode == "absolute" else icon.name}
    path.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.chdir(path.parent.parent)

    if mode == "missing":
        with pytest.raises(DeploymentConfigError) as caught:
            load_deployment_config(path)
        assert caught.value.code == "path_unavailable"
        assert caught.value.field == "application.icon_path"
        assert str(icon) not in str(caught.value)
        return

    config = load_deployment_config(path)
    assert config.application.icon_path == (None if mode == "default" else icon)
    assert str(icon) not in repr(config.application)
    assert not config.control_dir.exists()
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Строгий ограниченный JSON и приватные сообщения
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("content", "code"), [
    (None, "config_read"), (b"\xff", "config_json"), (b"{", "config_json"),
    (b'{"schema_version":1,"schema_version":1}', "config_json"),
    (b'{"restart":{"window":NaN}}', "config_json"), (b" " * (1024 * 1024 + 1), "config_size"),
        (b"[1,2]", "config_object"), (b"[" * 1100, "config_json"),
], ids=["absent", "encoding", "syntax", "duplicate", "nan", "oversized", "array", "depth"])
def test_json_failures(
    tmp_path: Path,
    content: bytes | None,
    code: str,
    ) -> None:

    """
    Bound the read and reject malformed JSON with fixed diagnostic codes.

    :param tmp_path: Isolated file directory.
    :type tmp_path: Path

    :param content: File bytes, or None to leave the file absent.
    :type content: bytes | None

    :param code: Expected public error code.
    :type code: str
    """

    # tmp_path — отдельный каталог.
    # content — ошибочные байты, без реальных конфигов.
    # code — ожидаемая безопасная категория отказа.

    path = tmp_path / "secret-path.json"
    if content is not None:
        path.write_bytes(content)

    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)

    assert caught.value.code == code
    assert "secret-path" not in str(caught.value)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Явные пути собственного Caddy без исполнения binary
#------------------------------------------------------------------------------------------------------------------
def test_managed_caddy(
    deployment: tuple[Path, dict[str, Any]],
    ) -> None:

    """
    Check managed paths without executing Caddy or replacing existing CA data.

    :param deployment: Synthetic deployment fixture.
    :type deployment: tuple[Path, dict[str, Any]]
    """

    # deployment — пустой binary намеренно не может пройти настоящий запуск.

    path, value = deployment
    (path.parent / "caddy.exe").write_bytes(b"")
    (path.parent / "Caddyfile").write_text("synthetic-invalid-caddyfile", encoding="utf-8")
    data = path.parent / "existing-ca"
    data.mkdir()
    marker = data / "synthetic-marker"
    marker.write_bytes(b"keep-existing-ca")
    value["caddy"] = {"mode": "managed", "executable": "caddy.exe", "config": "Caddyfile",
                      "data_dir": "existing-ca"}
    path.write_text(json.dumps(value), encoding="utf-8-sig")
    config = load_deployment_config(path)
    assert config.caddy.data_dir == data
    assert marker.read_bytes() == b"keep-existing-ca"
    assert "existing-ca" not in repr(config)

    (path.parent / "caddy.exe").unlink()
    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)

    assert (caught.value.code, caught.value.field) == ("path_unavailable", "caddy")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Проверка вложенного конфига и безопасная подсказка
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("component", ["notifications", "commands"])
def test_component_failure(
    deployment: tuple[Path, dict[str, Any]],
    component: str,
    ) -> None:

    """
    Report which existing component configuration needs its dedicated validator.

    :param deployment: Synthetic deployment fixture.
    :type deployment: tuple[Path, dict[str, Any]]

    :param component: Enabled component whose JSON is invalidated.
    :type component: str
    """

    # deployment — общая схема остаётся допустимой.
    # component — только этот связанный файл содержит подставную ошибку.

    path, value = deployment
    path.write_text(json.dumps(value), encoding="utf-8")
    (path.parent / value[component]["config"]).write_text('{"secret-value":123}', encoding="utf-8")
    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)

    assert (caught.value.code, caught.value.field) == ("component_config", component)
    assert "secret-value" not in str(caught.value)
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Координаты синтаксиса, неизвестных и неверно вложенных полей
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("case", ["syntax", "misplaced", "unknown"])
def test_deployment_diagnostic_locations(
    deployment: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    case: str,
    ) -> None:

    """
    Print precise deployment diagnostic coordinates without exposing arbitrary keys, paths or values.

    :param deployment: Synthetic file and valid component references.
    :type deployment: tuple[Path, dict[str, Any]]

    :param capsys: Captured main CLI output.
    :type capsys: pytest.CaptureFixture[str]

    :param case: Invalid syntax, misplaced time settings, or multiple unknown keys.
    :type case: str
    """

    # deployment — изолированная копия структуры, без службы и рабочих файлов.
    # capsys — проверяем именно сообщение CLI, включая номера строк.
    # case — содержимое во всех случаях должно остаться скрытым.

    path, value = deployment
    if case == "syntax":
        content = '{\n  "private-key": "private-value",\n}'
        code = "config_json"
        places = [(3, 1)]
    elif case == "misplaced":
        content = json.dumps({**value, "trusted_time": {"sources": []}}, indent=2)
        code = "misplaced_trusted_time"
        places = [(content[:content.index('"trusted_time"')].count("\n") + 1, 3)]
    else:
        value["commands"]["private-key"] = "private-value"
        value["commands"]["another-private-key"] = "private-value"
        content = json.dumps(value, indent=2)
        code = "config_unknown"
        places = [(index, 5) for index, line in enumerate(content.splitlines(), 1) if '"private-value"' in line]

    path.write_text(content, encoding="utf-8-sig")
    assert main(["--config", str(path), "--check-config"]) == 1
    output = capsys.readouterr().out
    assert f"code={code}" in output
    for line, column in places:
        assert f"Строка {line}, столбец {column}." in output
    assert "private-" not in output and str(path) not in output
    if case == "misplaced":
        assert "commands.config" in output
    if case == "syntax":
        assert "Запятая находится на строке 2, столбец 33." in output
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Отказ Windows-оператору при открытии служебного lock
#------------------------------------------------------------------------------------------------------------------
def test_foreground_control_access(
    deployment: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    ) -> None:

    """
    Report denied foreground startup separately from a valid deployment configuration.

    :param deployment: Synthetic deployment and component configuration.
    :type deployment: tuple[Path, dict[str, Any]]

    :param capsys: Captured CLI output.
    :type capsys: pytest.CaptureFixture[str]

    :param monkeypatch: Injection of a denied lock open without changing filesystem ACLs.
    :type monkeypatch: pytest.MonkeyPatch
    """

    # deployment — подставные JSON без службы и настоящих журналов.
    # capsys — проверяем сообщение запуска, в котором нет пути из исключения.
    # monkeypatch — не меняем права в ОС и не запускаем процессы.

    path, value = deployment
    path.write_text(json.dumps(value), encoding="utf-8")
    control = path.parent / value["control_dir"]
    control.mkdir()
    lock = control / "manager.lock"
    lock.write_bytes(b"0")
    monkeypatch.setattr("remote_watch.gateway_server.manager.ProcessLock.open",
                        Mock(side_effect=PermissionError("private-lock-path")))
    permissions = Mock()
    monkeypatch.setattr("remote_watch.gateway_server.manager.private_directory", permissions)

    base_args = ["--config", str(path)]
    assert main([*base_args, "--check-config"]) == 0
    capsys.readouterr()
    assert main([*base_args, "--start"]) == 1
    output = capsys.readouterr().out
    assert "code=control_access field=control_dir" in output and "start-service.cmd" in output
    assert "private-lock-path" not in output and str(path) not in output
    assert lock.read_bytes() == b"0"
    permissions.assert_not_called()
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Причина отказа связанного JSON без раскрытия его содержимого
#------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("component", "failure", "code", "field_name", "hint"), [
    ("commands", "missing", "config_read", "config", "права чтения"),
    ("notifications", "missing", "config_read", "config", "права чтения"),
    ("commands", "json", "config_json", "config", "Строка 3"),
    ("notifications", "json", "config_json", "config", "синтаксис JSON"),
    ("commands", "legacy", "config_unknown", "remote_command_sources[0]", "неизвестные поля"),
    ("commands", "unknown", "config_unknown", "remote_command_sources[0]", "неизвестные поля"),
    ("commands", "time", "time_timeout", "trusted_time.sources[0].timeout", "от 0.1 до 3 секунд"),
    ("notifications", "unknown", "config_fields", "config", "допустимые поля"),
])
def test_component_diagnostics(
    deployment: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    component: str,
    failure: str,
    code: str,
    field_name: str,
    hint: str,
    ) -> None:

    """
    Preserve actionable component diagnostics without exposing paths, keys or values.

    :param deployment: Synthetic linked configuration files.
    :type deployment: tuple[Path, dict[str, Any]]

    :param capsys: Captured CLI output.
    :type capsys: pytest.CaptureFixture[str]

    :param component: Component whose configuration fails.
    :type component: str

    :param failure: Missing file, syntax error or unsupported field.
    :type failure: str

    :param code: Expected nested diagnostic category.
    :type code: str

    :param field_name: Expected schema path within the linked file.
    :type field_name: str

    :param hint: Expected fragment of the fixed operator hint.
    :type hint: str
    """

    # deployment/capsys — подставные файлы и вывод общего CLI; сеть и рабочие конфиги не нужны.
    # component/failure — воспроизводим неверное старое имя, приватный ключ и другие причины.
    # code/field_name/hint — вложенная диагностика должна сохранить причину, а не только компонент.

    path, value = deployment
    path.write_text(json.dumps(value), encoding="utf-8")
    linked = path.parent / value[component]["config"]
    content = json.loads(linked.read_text(encoding="utf-8-sig"))
    if failure == "missing":
        linked.unlink()
    elif failure == "json":
        linked.write_text('{\n"secret-key": "secret-value",\n}', encoding="utf-8")
    elif failure == "time":
        content["trusted_time"] = {"sources": [
            {"provider": "utctime", "timeout": 5},
            {"provider": "https_date", "accuracy": 1},
        ]}
        document = json.dumps(content, indent=2)
        linked.write_text(document, encoding="utf-8")
    else:
        target = content["remote_command_sources"][0] if component == "commands" else content
        target["command_display_mode" if failure == "legacy" else "secret-key"] = "secret-value"
        linked.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(DeploymentConfigError) as caught:
        load_deployment_config(path)

    error = caught.value
    assert (error.code, error.field) == ("component_config", component)
    assert (error.component_code, error.component_field) == (code, field_name)
    assert hint in error.hint

    assert main(["--config", str(path), "--check-config"]) == 1
    output = capsys.readouterr().out
    assert f"component_code={code} component_field={field_name}" in output
    assert hint in output
    if failure == "time":
        timeout_line = document[:document.index('"timeout"')].count("\n") + 1
        assert f"Строка {timeout_line}, столбец 9." in output
        assert "trusted_time.sources[1].endpoint" in output
    for private in ("secret-key", "secret-value", str(linked), str(path)):
        assert private not in output + str(error) + repr(error)

    # Неизвестное исключение с похожими атрибутами не становится источником подсказок.
    unknown = ValueError("secret-value")
    unknown.hint = "secret-key"
    sanitized = DeploymentConfigError("component_config", component, component_error=unknown)
    assert sanitized.component_code is None and sanitized.hint is None
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Успех, отказ и обязательность явного режима проверки
#------------------------------------------------------------------------------------------------------------------
def test_cli(
    deployment: tuple[Path, dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
    ) -> None:

    """
    Check honest CLI outcomes and private parse errors without process startup.

    :param deployment: Synthetic deployment fixture.
    :type deployment: tuple[Path, dict[str, Any]]

    :param capsys: Captured console output.
    :type capsys: pytest.CaptureFixture[str]
    """

    # deployment — только подставные файлы.
    # capsys — проверка понятного результата и отсутствия приватных аргументов.

    path, value = deployment
    path.write_text(json.dumps(value), encoding="utf-8")
    assert main(["--config", str(path), "--check-config"]) == 0
    assert "Процессы не запускались" in capsys.readouterr().out

    for argv in (["--config", str(path)], ["--config", str(path), "--check-config", "--secret-value"]):
        with pytest.raises(SystemExit) as caught:
            main(argv)
        assert caught.value.code == 2
        output = capsys.readouterr()
        assert "secret-value" not in output.err
        assert str(path) not in output.err

    path.unlink()
    assert main(["--config", str(path), "--check-config"]) == 1
    assert "code=config_read field=config" in capsys.readouterr().out
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# ТЕСТ : Ограничения Python API и приватность repr
#------------------------------------------------------------------------------------------------------------------
def test_typed_models(
    deployment: tuple[Path, dict[str, Any]],
    ) -> None:

    """
    Apply essential invariants to Python construction as well as JSON parsing.

    :param deployment: Synthetic deployment fixture.
    :type deployment: tuple[Path, dict[str, Any]]
    """

    # deployment — источник корректной typed-модели для независимых изменений.

    path, value = deployment
    path.write_text(json.dumps(value), encoding="utf-8")
    config = load_deployment_config(path)
    assert "lv.example.test" not in repr(config)
    assert str(path.parent) not in repr(config)
    with pytest.raises(ValueError):
        replace(config, notifications=None, commands=None)

    with pytest.raises(ValueError):
        ComponentConfig(config=Path("relative"), port=8765)

    with pytest.raises(ValueError):
        CaddyConfig(mode="managed")

    with pytest.raises(ValueError):
        LifecycleConfig(heartbeat_interval=float("nan"))

    with pytest.raises(ValueError):
        replace(config, caddy=CaddyConfig(mode="managed", executable=path, config=path,
                                          data_dir=config.log_dir / "ca"))

    error = DeploymentConfigError("secret-value", "secret-field")
    assert (error.code, error.field) == ("config_value", "config")
#------------------------------------------------------------------------------------------------------------------

#------------------------------------------------------------------------------------------------------------------
# СЛУЖЕБНЫЙ БЛОК : Сообщение о назначении файла
#------------------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    print("Модуль тестов не предназначен для прямого запуска. Используйте pytest.")
#------------------------------------------------------------------------------------------------------------------
