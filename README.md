# inv-trend-platform

多资产因果研究、趋势监控与静态展示的一体化平台：围绕多周期行情数据治理、标准阶段研究流程、海龟突破提醒、多策略回测、实时监控与固定展示页面，提供可复现、可审计、可扩展的工程骨架。

> 历史检查点中的用例数与运行状态仅代表当时快照，不代表当前规模；当前状态以本仓库实际运行与 CI 结果为准。

## 主要能力

| 领域 | 说明 |
| --- | --- |
| 行情数据 | `data/api.py` 的 `HistoricalDataService` 对外统一入口；K 线采集、转换、保存与读取走 `data/pipeline/` 四阶段流水线，支持来源审计、数据血缘与认证门禁 |
| 因果研究 | `research` 七阶段研究链路：多方法、多组参数网格、时间回放与实验谱系，产物落库 `data/metadata/研究目录_v3.sqlite3` |
| 策略回测 | `backtest` 统一回测、策略对比与 HTML 报告导出；默认研究对象为八个股票/ETF 与 2020–2024 十个半年窗口，全部为 `RESEARCH_ONLY` |
| 趋势监控 | `monitor` 定时扫描、六状态判定、决策快照、事件 outbox、Webhook 重试、进程监督与 FastAPI 只读看板 |
| 提醒与检测 | `alert` 海龟突破提醒与持续监视；`detect` 单次检测器扫描 |
| 静态展示 | `pages` 管理固定展示页面（流水线看板、审计汇报、美股 Top100 等）的列表、导出与本地预览 |
| 工程治理 | 统一 CLI、环境自检、架构依赖边界测试、存储治理、原子写入与完整性校验 |

## 目录结构

```text
inv-trend-platform/
├─ src/inv_trend/            # 核心包
│  ├─ adapters/              # 数据源、券商/交易、通知等外部适配
│  ├─ application/           # 用例编排（日度扫描、回测、研究、监控）
│  ├─ cli/                   # 命令行入口（含统一入口与 doctor）
│  ├─ config/                # 配置模型与加载
│  ├─ core/                  # 纯工具：时间、数学、序列化、标识
│  ├─ data/                  # 行情数据服务、流水线与血缘
│  ├─ domain/                # 领域模型与规则
│  ├─ infra/                 # 基础设施
│  ├─ monitoring/            # 监控判定、调度与看板
│  ├─ notifications/         # 通知渠道与格式化
│  ├─ observability/         # 审计、指标与静态展示
│  ├─ ports/                 # 跨层 Protocol 与纯 DTO
│  ├─ storage/               # SQLite/DuckDB/文件存储
│  └─ webapi/                # Web 接口
├─ tests/                    # 单元、集成与架构边界测试
├─ frontend/                 # 纯 ES Module + hash 路由 + 本地 ECharts 前端
├─ scripts/                  # 运维、数据快照与治理脚本
├─ research/                 # 研究脚本与实验
├─ config/                   # 策略/资产配置文件
├─ docs/                     # 规范、架构、运维与验收文档
├─ deliverables/             # 展示产物（HTML 等）
├─ processed_data/           # 统一处理后数据集
└─ data/                     # 本地行情/数据库（体积大，不随 Git 分发）
```

## 安装

要求 Python 3.10+（当前验证环境为 3.12），Windows 时区数据由 `tzdata` 提供。

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

python -m pip install -e ".[test]"
```

可选依赖组：

- `monitoring`：FastAPI / Uvicorn 只读看板
- `okx`：OKX 数据源与实时订阅
- `mt5`：MetaTrader 5 数据源（仅 Windows）

```bash
python -m pip install -e ".[test,monitoring]"
```

## 快速开始

### 1. 环境自检

```bash
inv-trend doctor
```

输出 Python 版本、必需/可选依赖、`data/`、`config/`、`deliverables/` 目录与项目版本。存在必需依赖缺失时返回非零退出码；可选依赖缺失只给出 `WARN`。

### 2. 统一命令行入口

所有能力收敛到 `inv-trend` 一个命令，子命令参数原样透传给既有脚本：

```bash
inv-trend --version
inv-trend --help
inv-trend doctor
inv-trend research --data data study --study-id 本地滚动验证_v4
inv-trend research --data data verify --study-id 本地滚动验证_v4
inv-trend research --data data report --study-id 本地滚动验证_v4 --output 本地研究评审_v4.html
inv-trend pages list
inv-trend pages serve --port 8765
```

| 子命令 | 对应旧入口 | 用途 |
| --- | --- | --- |
| `data` | `turtle-data` | 数据构建与多资产提醒 |
| `detect` | `turtle-detect` | 检测器单次扫描 |
| `alert` | `turtle-alert` | 海龟突破提醒与持续监视 |
| `daily` | `turtle-daily` | 日度扫描与分阶段工作流 |
| `backtest` | `turtle-backtest` | 统一策略回测与报告 |
| `market-data` | `market-data` | 历史行情采集、校验、审计与迁移 |
| `storage` | `storage`（存储治理） | 存储治理：summary / verify / clean / backup |
| `research` | `research-stages` | 七阶段因果研究 |
| `monitor` | `trend-monitor` | 监控运行、监督、回放与只读看板 |
| `pages` | `static-pages` | 固定展示页面列表、导出与预览 |
| `doctor` | — | 环境自检 |
| `version` | — | 显示版本号 |

未安装 console script 时，可设置 `PYTHONPATH=src` 后使用模块方式运行：

```powershell
$env:PYTHONPATH = "src"
python -m inv_trend.cli.统一入口 doctor
```

旧控制台脚本名（`turtle-data`、`research-stages`、`static-pages`、`trend-monitor` 等）**全部保留**，既有任务计划与脚本无需改动。

### 3. 惰性导入与启动性能

`data`、`detect`、`alert` 等 CLI 将 pandas 等重依赖推迟到参数解析完成之后加载；统一入口也只按需导入目标子命令模块。因此 `--help`、`doctor`、参数错误路径保持轻量启动，不因未使用的能力拖慢。

## 配置与数据

- `data/`、`processed_data/` 体积较大，不纳入 Git 分发；克隆后需准备本地行情数据或运行采集命令，不要覆盖正式数据库。
- 敏感配置（如 `.env`、`config/strategies.yaml`）仅在本机维护，不从他人环境覆盖。
- 长期权威存储为 `data/metadata/研究目录_v3.sqlite3`；HTML 与验收回执是只读导出，不是阶段间交换协议。
- 静态展示页面由 `src/inv_trend/observability/静态展示/` 统一管理，说明见 [静态展示模块](docs/静态展示模块_v1.md)。

## 测试与质量

```bash
# Windows 推荐入口（pytest --basetemp 到 .tmp）
powershell -ExecutionPolicy Bypass -File scripts/run_tests.ps1 -q

# 或直接运行
python -m pytest -q
python -m pytest -q tests/test_architecture_boundaries.py

# 静态未使用代码检查
python -m ruff check src scripts research tests --select F
```

- 架构依赖边界由 `tests/test_architecture_boundaries.py` 固定：`DECLARED_PACKAGE_EDGES` 为已评审的包级依赖集合，跨层接口集中在 `inv_trend/ports`。
- 提交与 PR 触发 GitHub Actions CI（`windows-latest` + Python 3.10），运行全量测试与架构边界检查。
- 目录治理默认只读，`--apply` 需先审阅清单并在停止测试/构建写入后执行，见 [仓库目录治理](docs/仓库目录治理_v1.md)。

## 文档

- [模块依赖契约](docs/模块依赖契约_v1.md)：分层表、依赖图与接口清单
- [数据管理流水线规范](docs/数据管理流水线规范_v1.md)：四阶段、字段、注册表与扩展方式
- [阶段输入输出规范](docs/阶段输入输出规范_v1.md)：字段、接口、版本、状态与事务
- [阶段数据库定义](docs/阶段数据库定义_v1.sql)：增量表 DDL
- [监控架构](docs/monitoring_architecture.md)、[监控运维](docs/monitoring_operations.md)、[监控验收](docs/monitoring_acceptance.md)
- [静态展示模块](docs/静态展示模块_v1.md)
- [研究方法依据](docs/研究方法依据_v1.md)
- [仓库目录治理](docs/仓库目录治理_v1.md)

## 投研边界

- 全部研究结果均为 `RESEARCH_ONLY`，不构成实盘信号服务或收益承诺。
- 默认研究对象：八个已有股票/ETF、2020–2024 十个半年窗口、三方法各 12 组；手续费 5bps、滑点 5bps、下一开盘成交、上一日成交量限制，并包含成本翻倍/延迟 2 根压力场景。
- 现金账户仅做多，负向信号转为空仓；跨窗不断仓、不重置资金。
- 标的历史选择偏差、公司行动/日历版本、分红税费及未来纸上交易尚未认证；未知账户不能通过执行确认，系统不自动下单。