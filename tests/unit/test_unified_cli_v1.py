"""统一 CLI 与 doctor 环境自检的单元测试（不触达行情数据与网络）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from inv_trend import __version__
from inv_trend.cli import doctor as doctor_cli
from inv_trend.cli import 统一入口 as unified_cli


def test_version_subcommand_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert unified_cli.main(["version"]) == 0
    assert f"inv-trend-platform {__version__}" in capsys.readouterr().out


def test_version_flag_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        unified_cli.main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_no_arguments_prints_help_and_returns_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert unified_cli.main([]) == 2
    out = capsys.readouterr().out
    assert "inv-trend-platform 统一命令行入口" in out
    assert "doctor" in out


def test_unknown_command_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        unified_cli.main(["no-such-command"])
    assert excinfo.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize("command", sorted(unified_cli._COMMANDS))
def test_every_command_help_passthrough_exits_zero(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if command == "version":
        pytest.skip("version 没有独立参数解析器")
    with pytest.raises(SystemExit) as excinfo:
        unified_cli.main([command, "--help"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip(), f"{command} --help produced no output"


def test_pages_list_runs_through_unified_entry(capsys: pytest.CaptureFixture[str]) -> None:
    assert unified_cli.main(["pages", "list"]) == 0
    assert "pipeline-board" in capsys.readouterr().out


def test_sys_argv_style_command_forwards_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        unified_cli.main(["data", "--help"])
    assert excinfo.value.code == 0
    assert "{build,build-metal-tech-core,us-trend-alerts}" in capsys.readouterr().out


def test_dispatch_restores_sys_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    original = ["pytest", "--custom-flag"]
    monkeypatch.setattr(sys, "argv", list(original))
    assert unified_cli.main(["version"]) == 0
    assert sys.argv == original


def test_doctor_reports_warn_for_missing_directories(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert doctor_cli.main(["--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "[WARN] 行情数据目录" in out
    assert "FAIL 0" in out


def test_doctor_passes_when_directories_and_dependencies_exist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(doctor_cli, "_has_module", lambda name: True)
    for folder in ("data", "config", "deliverables"):
        (tmp_path / folder).mkdir()
    assert doctor_cli.main(["--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "[WARN]" not in out
    assert f"inv-trend-platform {__version__}" in out


def test_doctor_returns_one_when_required_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(doctor_cli, "_has_module", lambda name: name != "numpy")
    assert doctor_cli.main(["--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] 依赖 numpy" in out
    assert "FAIL 1" in out