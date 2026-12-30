"""inv-trend-platform 统一命令行入口。

用法：
    inv-trend <command> [参数...]
    python -m inv_trend.cli.统一入口 <command> [参数...]

子命令与原控制台脚本一一对应，参数原样透传；旧脚本名全部保留以兼容既有任务计划：
    data / detect / alert / daily / backtest / market-data /
    storage / research / monitor / pages / positions / ops / doctor / version
"""

from __future__ import annotations

import argparse
import importlib
import inspect
import sys

from inv_trend import __version__

# 子命令 -> (模块路径, 说明)；顺序即帮助文档中的顺序
_COMMANDS: dict[str, tuple[str, str]] = {
    "data": ("inv_trend.cli.data", "数据构建与多资产提醒（build / build-metal-tech-core / us-trend-alerts）"),
    "detect": ("inv_trend.cli.detect", "海龟检测器单次扫描"),
    "alert": ("inv_trend.cli.alert", "海龟突破提醒与持续监视"),
    "daily": ("inv_trend.cli.daily", "日度扫描与分阶段工作流（run / backtest / data-update 等）"),
    "backtest": ("inv_trend.cli.backtest", "统一策略回测、对比与报告"),
    "market-data": ("inv_trend.cli.market_data", "历史行情采集、校验、审计与迁移"),
    "storage": ("inv_trend.cli.存储治理_v1", "存储治理（summary / verify / clean / backup）"),
    "research": ("inv_trend.cli.分阶段研究_v1", "七阶段因果研究（study / stage / verify / report）"),
    "monitor": ("inv_trend.cli.监控运行", "监控扫描、监督、回放与只读看板"),
    "pages": ("inv_trend.cli.静态展示", "固定展示页面列表、导出与只读预览"),
    "positions": ("inv_trend.cli.positions", "持仓台账：list / open / fill / close / review / snapshot"),
    "ops": ("inv_trend.cli.ops", "调度与告警：run-once / health / events --write"),
    "doctor": ("inv_trend.cli.doctor", "环境自检：Python、依赖与常用目录"),
    "version": ("", "显示版本号"),
}


def _safe_console() -> None:
    """在非中文代码页的控制台上避免中文帮助信息触发编码错误。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):
            pass


def _accepts_argv(entry) -> bool:
    """判断入口函数是否显式接收 argv 列表；否则按 sys.argv 方式调用。"""
    try:
        parameters = list(inspect.signature(entry).parameters.values())
    except (TypeError, ValueError):
        return False
    positional = (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )
    return any(parameter.kind in positional for parameter in parameters)


def _dispatch(command: str, rest: list[str]) -> int:
    if command == "version":
        print(f"inv-trend-platform {__version__}")
        return 0
    module_name, _ = _COMMANDS[command]
    module = importlib.import_module(module_name)
    entry = getattr(module, "main")
    saved = sys.argv
    sys.argv = [f"inv-trend {command}", *rest]
    try:
        if _accepts_argv(entry):
            result = entry(rest)
        else:
            result = entry()
    finally:
        sys.argv = saved
    return int(result or 0)


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="inv-trend",
        description="inv-trend-platform 统一命令行入口（多资产因果研究与监控平台）",
        epilog="例如：inv-trend doctor；inv-trend research --data data verify --study-id 三方法滚动定版_v3",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"inv-trend-platform {__version__}",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    for name, (_, help_text) in _COMMANDS.items():
        # add_help=False：子命令参数原样透传给对应脚本，--help 由脚本自己打印
        sub.add_parser(name, help=help_text, add_help=False)
    if not argv:
        parser.print_help()
        return 2
    namespace, rest = parser.parse_known_args(argv)
    if not namespace.command:
        parser.print_help()
        return 2
    return _dispatch(namespace.command, rest)


if __name__ == "__main__":
    raise SystemExit(main())