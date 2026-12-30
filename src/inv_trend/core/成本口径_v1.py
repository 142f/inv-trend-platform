"""成本与执行口径单一真源（v1）。

本模块把纸账成交、面板回测、EMA 研究回测三处历史上各自硬编码的
佣金 / 滑点 / 印花税 / 最低佣金收敛到同一个 ``CostModel`` 与同一份
``config/成本口径_v1.json``。

语义约定（重要，改动前必读）：

1. **滑点进成交价，佣金不进成交价**：``fill_price`` 把滑点直接加到
   成交价格上（买入上滑、卖出下滑），返回的是含滑点的成交价；佣金、
   印花税等费用由 ``fees`` 按成交名义本金另行计算，只进费用 / 盈亏，
   不回写成交价。
2. **买卖不对称**：滑点方向与印花税方向都按成交侧区分——买入价上滑、
   卖出价下滑；印花税仅在卖出侧收取（``stamp_duty_bps``），买入不收。
3. **最低佣金取大**：佣金先按名义本金比例计算，再与 ``min_commission``
   取大；印花税在佣金（含最低佣金）之外叠加。
4. **币种可选**：历史纸账 / 回测代码没有显式币种，``currency`` 默认为
   ``None``（未指定）。若未来接入 A 股现金账户，应显式配置为 ``CNY``
   并启用卖出印花税；启用前必须同步更新回测基线，不得静默改变数值。
5. **显式覆盖优先**：消费端构造函数 / 函数参数仍可显式传入 bps（例如
   压力测试的费用翻倍），覆盖配置值；配置文件缺失或字段非法时直接
   抛异常，**不允许静默回退到代码内硬编码默认值**。

本模块只做纯计算与配置加载，不连接券商、不读写订单状态、不做撮合。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

CONFIG_FILENAME = "成本口径_v1.json"

#: 必须存在且为非负有限数值的 bps 字段。
_REQUIRED_NUMERIC_FIELDS = (
    "commission_bps",
    "min_commission",
    "slippage_bps",
    "stamp_duty_bps",
)

#: 成交侧别名：研究代码里的 long/short 与纸账的 BUY/SELL 等价。
_SIDE_ALIASES = {
    "BUY": 1,
    "LONG": 1,
    "SELL": -1,
    "SHORT": -1,
}


def _repo_root() -> Path:
    """仓库根目录：src/inv_trend/core/成本口径_v1.py 向上三级。"""

    return Path(__file__).resolve().parents[3]


def default_config_path() -> Path:
    """定位默认配置：环境变量 > 仓库根 config/ > 当前工作目录 config/。

    找不到文件时仍返回首选路径，由 :func:`load_cost_model` 抛出带路径的
    明确异常，而不是返回一个硬编码默认模型。
    """

    env_path = os.environ.get("INV_TREND_COST_CONFIG")
    if env_path:
        return Path(env_path)
    candidates = (
        _repo_root() / "config" / CONFIG_FILENAME,
        Path.cwd() / "config" / CONFIG_FILENAME,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


@dataclass(frozen=True)
class CostModel:
    """一套成本参数（bps 口径；``min_commission`` 为绝对金额）。

    - ``commission_bps``：佣金率（买卖双边，按成交名义本金）。
    - ``min_commission``：单笔最低佣金（绝对金额，0 表示不启用）。
    - ``slippage_bps``：滑点率（买入上滑 / 卖出下滑，进成交价）。
    - ``stamp_duty_bps``：卖出印花税（仅卖出侧；0 表示不收取）。
    - ``currency``：币种代码（如 ``CNY`` / ``USD``），未指定为 ``None``。
    """

    commission_bps: float
    min_commission: float
    slippage_bps: float
    stamp_duty_bps: float
    currency: str | None = None

    def __post_init__(self) -> None:
        for name in _REQUIRED_NUMERIC_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} 必须是数值，实际为 {value!r}")
            if not math.isfinite(float(value)):
                raise ValueError(f"{name} 必须是有限数值，实际为 {value!r}")
            if float(value) < 0:
                raise ValueError(f"{name} 不能为负，实际为 {value!r}")
        if self.currency is not None and not isinstance(self.currency, str):
            raise ValueError(f"currency 必须是字符串或 None，实际为 {self.currency!r}")


def _extract_field(section: dict[str, Any], field: str, config_path: Path) -> float:
    """读取字段，兼容 ``{"value": x, "note": "..."}`` 与裸数值两种写法。"""

    if field not in section:
        raise KeyError(
            f"成本口径配置缺少字段 {field!r}（{config_path}）；"
            "请补齐后再运行，禁止在代码中静默使用默认成本。"
        )
    node = section[field]
    if isinstance(node, dict):
        if "value" not in node:
            raise ValueError(
                f"成本口径字段 {field!r} 的说明对象缺少 value（{config_path}）"
            )
        raw = node["value"]
    else:
        raw = node
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"成本口径字段 {field!r} 必须是数值，实际为 {raw!r}（{config_path}）"
        )
    if not math.isfinite(float(raw)):
        raise ValueError(
            f"成本口径字段 {field!r} 必须是有限数值，实际为 {raw!r}（{config_path}）"
        )
    if float(raw) < 0:
        raise ValueError(
            f"成本口径字段 {field!r} 不能为负，实际为 {raw!r}（{config_path}）"
        )
    return float(raw)


def load_cost_model(name: str = "default", path: str | Path | None = None) -> CostModel:
    """加载指定 profile 的成本模型。

    :param name: profile 名。配置为扁平结构时只允许 ``"default"``；
        若配置含 ``profiles`` 映射，则读取 ``profiles[name]``。
    :param path: 显式配置路径；默认按 :func:`default_config_path` 定位。
    :raises FileNotFoundError: 配置文件不存在（不静默回退）。
    :raises ValueError: 配置 JSON 损坏、字段类型非法或为负。
    :raises KeyError: 缺少必需字段或 profile。
    """

    config_path = Path(path) if path is not None else default_config_path()
    if not config_path.is_file():
        raise FileNotFoundError(
            f"成本口径配置不存在：{config_path}。"
            f"请确认 config/{CONFIG_FILENAME} 已随仓库提供，"
            "或通过环境变量 INV_TREND_COST_CONFIG / path 参数指定；"
            "本模块不会在文件缺失时静默使用代码内默认值。"
        )

    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"成本口径配置无法解析：{config_path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError(f"成本口径配置顶层必须是对象：{config_path}")

    if isinstance(payload.get("profiles"), dict):
        profiles = payload["profiles"]
        if name not in profiles:
            available = ", ".join(sorted(profiles)) or "(空)"
            raise KeyError(
                f"成本口径配置中不存在 profile {name!r}（{config_path}）；"
                f"可用 profile：{available}"
            )
        section = profiles[name]
    else:
        if name != "default":
            raise KeyError(
                f"成本口径配置为扁平结构，只支持 name='default'，"
                f"收到 {name!r}（{config_path}）"
            )
        section = payload

    if not isinstance(section, dict):
        raise ValueError(f"成本口径 profile {name!r} 必须是对象：{config_path}")

    values = {
        field: _extract_field(section, field, config_path)
        for field in _REQUIRED_NUMERIC_FIELDS
    }

    currency_node = section.get("currency")
    if isinstance(currency_node, dict):
        currency = currency_node.get("value")
    else:
        currency = currency_node
    if currency is not None and not isinstance(currency, str):
        raise ValueError(
            f"currency 必须是字符串或 null，实际为 {currency!r}（{config_path}）"
        )

    return CostModel(currency=currency, **values)


def _side_sign(side: str) -> int:
    normalized = str(side).strip().upper()
    if normalized not in _SIDE_ALIASES:
        raise ValueError(
            f"side 必须是 BUY/SELL（或 long/short），实际为 {side!r}"
        )
    return _SIDE_ALIASES[normalized]


def fill_price(side: str, price: float, model: CostModel) -> float:
    """含滑点的成交价：买入上滑、卖出下滑，四舍五入到 4 位小数。

    滑点只影响成交价；佣金 / 印花税由 :func:`fees` 另行计算。
    """

    if isinstance(price, bool) or not isinstance(price, (int, float)):
        raise ValueError(f"price 必须是数值，实际为 {price!r}")
    if not math.isfinite(float(price)) or float(price) <= 0:
        raise ValueError(f"price 必须为正数，实际为 {price!r}")

    sign = _side_sign(side)
    slip = Decimal(str(model.slippage_bps)) / Decimal(10_000)
    factor = Decimal(1) + Decimal(sign) * slip
    raw = Decimal(str(price)) * factor
    return float(raw.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def fees(notional: float, side: str, model: CostModel) -> float:
    """单笔费用：佣金（与最低佣金取大）+ 卖出印花税。

    :param notional: 成交名义本金（通常为含滑点成交价 × 数量），非负。
    :param side: ``BUY`` / ``SELL``（或 ``long`` / ``short``）。
    :returns: 费用金额（未做额外四舍五入；调用方按展示精度自行 round）。
    """

    if isinstance(notional, bool) or not isinstance(notional, (int, float)):
        raise ValueError(f"notional 必须是数值，实际为 {notional!r}")
    if not math.isfinite(float(notional)) or float(notional) < 0:
        raise ValueError(f"notional 不能为负，实际为 {notional!r}")

    sign = _side_sign(side)
    notional_dec = Decimal(str(notional))
    commission = notional_dec * Decimal(str(model.commission_bps)) / Decimal(10_000)
    commission = max(commission, Decimal(str(model.min_commission)))

    stamp = Decimal(0)
    if sign < 0:  # 仅卖出侧收取印花税
        stamp = notional_dec * Decimal(str(model.stamp_duty_bps)) / Decimal(10_000)

    return float(commission + stamp)


def round_trip_cost_pct(model: CostModel) -> float:
    """一买一卖的总成本占名义本金比例（展示用）。

    假设买卖两侧名义本金相同且忽略价格漂移；最低佣金依赖单笔名义本金，
    无法表达为固定比例，因此本函数不包含最低佣金。精确单笔费用请用
    :func:`fees`。
    """

    total_bps = (
        2.0 * model.slippage_bps
        + 2.0 * model.commission_bps
        + model.stamp_duty_bps
    )
    return total_bps / 10_000.0


def with_overrides(
    model: CostModel,
    *,
    slippage_bps: float | None = None,
    commission_bps: float | None = None,
    stamp_duty_bps: float | None = None,
    min_commission: float | None = None,
) -> CostModel:
    """在不改变其它字段的前提下生成覆盖后的模型（供显式参数 / 压力测试）。"""

    changes: dict[str, float] = {}
    if slippage_bps is not None:
        changes["slippage_bps"] = float(slippage_bps)
    if commission_bps is not None:
        changes["commission_bps"] = float(commission_bps)
    if stamp_duty_bps is not None:
        changes["stamp_duty_bps"] = float(stamp_duty_bps)
    if min_commission is not None:
        changes["min_commission"] = float(min_commission)
    if not changes:
        return model
    return replace(model, **changes)
