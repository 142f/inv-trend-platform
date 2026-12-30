"""只读快照与追加式持仓台账（v1）。

该包只负责持仓事实、成交事件、账户汇总与平仓复盘，不连接券商、不提供 CLI、
也不直接修改 Web/前端。状态机联动通过 ``service.apply_to_state`` 完成。
"""

from .ledger import Fill, LedgerError, Position, PositionLedger
from .review import review, write_review
from .service import PositionService, account_snapshot, apply_to_state, facts_for

__all__ = [
    "Fill",
    "LedgerError",
    "Position",
    "PositionLedger",
    "PositionService",
    "account_snapshot",
    "apply_to_state",
    "facts_for",
    "review",
    "write_review",
]
