# processed_data

数据流水线的阶段产物，目录内容不入库（仅本 README 跟踪）。采用「唯一数据集 lake + 研究包清单 packages + 索引 catalog」的可复用布局，
同时保留旧的 `cleaned/`、`backtest_ready/`、`_archive_*` 作为兼容视图，业务文件不删除、不移动。

## 布局

```text
processed_data/
├── lake/<source>/<symbol>/<timeframe>.csv   唯一数据集仓库（30 个：24 原生 + 6 重采样派生 D1）
├── packages/<dataset>.json                  9 个研究包/窗口清单（只存引用、窗口参数与阶段配方，不存副本）
├── catalog/                                 统一索引与迁移台账
│   ├── catalog_v1.json                      数据集/研究包索引与统计
│   ├── migration_map_v1.csv                 旧路径 → 新目标映射（61 行，含 MD5/行数/逐值校验）
│   ├── migration_verify_v1.json             校验结果与收口核查（归档/子集/起点）
│   └── restructure_ledger_v1.json           lake 与归档硬链接台账（回滚依据）
├── raw_index/       来源发现目录（保留）
├── cleaned/         旧布局兼容视图：单标的清洗后 OHLCV（与 lake 共享 inode）
├── merged/          多标的合并数据（旧布局保留，当前为空）
├── backtest_ready/  旧布局兼容视图：回测包文件（内容可由 packages 清单现算复现）
├── logs/            质量、校验、对齐日志
├── metadata/        清单、字段字典、标的池决策、去重台账
├── us_trend_alerts/ 提醒生成的运行缓存（代码默认路径）
├── _archive_mt5_duplicates/  归档的重复/空 MT5 窗口副本（cleaned/、backtest_ready/）
└── _archive_external_subset/ 归档的外部标的子集副本（data_external_xau_btc）
```

### 复用规则

1. **唯一数据集只存一份**：同一 `(来源, 品种, 周期)` 只保留 `lake/<source>/<symbol>/<timeframe>.csv` 一份权威文件；
   旧 `cleaned/` 下的同内容副本通过硬链接共享同一 inode（0 额外占用）。
2. **研究包/窗口不复制数据**：不同起始年份、不同标的组合的「研究包」统一写入 `packages/<name>.json`，
   用 `datasets` 引用 + `window{start,end}` 描述；需要数据时按清单从 lake 现切（`ProcessedDataLocator.read_package`）。
3. **阶段产物以引用串联**：`cleaned`（lake 数据集）→ `merged`（同名合并规则）→ `backtest_ready`（研究包清单 + 回测就绪配方）
   只登记配方与引用，不重复落盘；旧 `backtest_ready/` 文件保留为兼容视图。
4. **D1 由 H4 派生**：`metal_tech_core` 的 6 个 H4 标的 D1 由同源 H4 按 UTC 日切重采样
   （open=first / high=max / low=min / close=last / volume=sum / spread=mean，保留 6 位），在 catalog 中标注 `derived_from` 与 `resample`。
5. **来源优先级与窗口参数化**：`config/数据去重与重叠治理_v1.yaml` 中统一配置 `windows.presets`、`windows.dataset_windows`、
   `source_priority`、`resample`、`dedupe.mode`。新目录只按 `来源_资产池_粒度` 命名，不再把起始年份写进目录名。
6. **同一阶段只留一份权威文件**：能从上一级引用时写清单不复制；业务文件不删除、不移动。

## 谁写入 / 谁读取

| 目录 | 写入方 | 读取方 |
| --- | --- | --- |
| `lake/` | `scripts/数据目录重构_v1.py build`（硬链接自旧 cleaned 权威文件） | `ProcessedDataLocator`、`core_dataset._discover_cleaned_sources`、`legacy.migrate_legacy_csv`、`审计服务` |
| `packages/` | `scripts/数据目录重构_v1.py build` | `ProcessedDataLocator.read_package` / `legacy_read_frame` |
| `catalog/` | `scripts/数据目录重构_v1.py build/verify`、`scripts/数据去重治理_v1.py` | 定位器、校验脚本、报告生成 |
| `cleaned/`（旧） | `builder.py` / `core_dataset.prepare_metal_tech_core_dataset` | 旧代码兼容读取；与新 lake 共享 inode |
| `merged/` | 现有流水线未启用 | 预留 |
| `backtest_ready/`（旧） | `builder.py` / `core_dataset` | 回测入口兼容读取，等价内容可由 packages 清单重建 |
| `metadata/` | 流水线清单、去重脚本台账/快照 | 审计、报告、校验 |
| `us_trend_alerts/cache/` | 提醒入口默认缓存 | 提醒入口 |
| `_archive_*` | 归档迁移（并发收口） | 只读审计；其中与 lake 等值的 2 份 xauusdc 文件已硬链接至 lake |

消费方兼容：`ProcessedDataLocator`（`src/inv_trend/data/资产定位_v1.py`）优先读 `catalog`/`lake`，
无 catalog 时自动回退旧 `cleaned/` 扫描；旧路径缺失时按 `migration_map_v1.csv` 回退到新目标。
`research/d1_suite` 等旧读取路径仍指向保留的 `cleaned/` 兼容视图。

## 参数化去重 / 去重叠

`config/数据去重与重叠治理_v1.yaml` + `scripts/数据去重治理_v1.py` 提供：

- `scan`：扫描 `cleaned`/`backtest_ready`（排除 `lake`、`packages`、`catalog`、`_archive_*`、`logs`、`metadata` 等），
  按 SHA-256 找完全重复组，按 `value_columns` 判断窗口包含、拼接等值与 H4→D1 重采样关系；
- `plan`：按 `canonical_preference` / `stage_priority` 选定权威文件，登记窗口视图、派生视图，生成资产视图清单；
- `apply`：`mode=hardlink` 将重复副本合并为同一 inode（可逆，写台账 `metadata/去重硬链接台账_v1.json`）；
- `verify`：校验全部活跃数据文件与内容基线一致、硬链接组完整；
- `resolve`：按 `--package` / `--symbol` / `--timeframe` / `--start` / `--end` / `--source` 参数解算应读取的唯一数据集与视图；
- `restore`：按台账把硬链接还原为独立副本（回滚去重）；
- `report`：输出去重指标与 HTML 报告。

## 目录重构（lake / packages / catalog）与回滚

```bash
# 1) 生成计划（只读，不改磁盘）
python scripts/数据目录重构_v1.py plan --out deliverables/processed_data_资产治理_20261231/restructure_plan.json
# 2) 落地新布局（建 lake 硬链接 + packages 清单 + catalog 映射与校验）
python scripts/数据目录重构_v1.py build --out deliverables/processed_data_资产治理_20261231/restructure_build.json
# 3) 复核（lake 与旧权威文件 samefile / MD5 / 索引一致）
python scripts/数据目录重构_v1.py verify --out deliverables/processed_data_资产治理_20261231/restructure_verify.json
# 4) 回滚预览 / 回滚（预览只输出动作；--apply 才执行：先还原归档独立副本，再移除 lake/packages/catalog）
python scripts/数据目录重构_v1.py rollback --out deliverables/processed_data_资产治理_20261231/restructure_rollback_preview.json
python scripts/数据目录重构_v1.py rollback --apply
```

回滚说明：重构只新增 `lake/`、`packages/`、`catalog/` 并创建硬链接，不删除、不移动任何旧文件；`rollback --apply`
默认先按 `catalog/restructure_ledger_v1.json` 的 `archive_links` 把归档中 2 个等值副本还原为独立文件，再仅删除三个新目录。
去重硬链接的回滚由 `scripts/数据去重治理_v1.py restore` 独立负责。迁移映射 `catalog/migration_map_v1.csv`
覆盖全部 61 个旧数据文件，逐行记录 MD5、行数、逐值一致性与校验结果。

## 权威数据集

回测按日期从下面的全量文件现切，不要再按 1 年、3 年、5 年各存一份。

| 目录（旧）/ lake 数据集 | 口径 | 实际范围 |
| --- | --- | --- |
| `cleaned/data_2010_xau_btc`、`backtest_ready/data_2010_xau_btc` / `lake/mt5/{btcusdc,xauusdc}/h4.csv` | MT5 `BTCUSDc` / `XAUUSDc` H4。**目录名里的 2010 不是起点，实际起点为 2018-02-09**。 | BTC 自 2018-02-09 08:00 UTC，XAU 自 2018-06-28 00:00 UTC，均至 2026-04-20 |
| `data_external_xau_btc_xag_eth` / `lake/external/{btcusdt_binance,ethusdt_binance,xagusd_dukas,xauusd_dukas}/h4.csv` | 币安 + Dukascopy，含 XAU、XAG、BTC、ETH。不与 MT5 报价合并。 | XAU H4 自 2005-01-02 |
| `data_external_equities` / `lake/nasdaq/*/d1.csv` | 18 只美股日线 | 多数自 2016-04-20 |
| `metal_tech_core` / `lake/<source>/<symbol>/d1.csv`（6 个派生） + `lake/nasdaq/*/d1.csv`（18 个股复用） | 日线核心池，独立来源 | 见该目录清单 |

以后新目录只按 `来源_资产池_粒度` 命名，不要再把起始年份写进目录名。

## 已归档的重复副本

同源、同周期、收盘价（外部那对还核对了开高低）完全对上的短窗口已移走，没有删除：

- `_archive_mt5_duplicates/`：`data_2020_xau_btc`、`data_2022_xau_btc`、`data_xau_earliest`，以及空目录 `data_2015_xau_btc`。`cleaned/` 与 `backtest_ready/` 各一份。
- `_archive_external_subset/`：`data_external_xau_btc`。它的回测文件是 `data_external_xau_btc_xag_eth` 里 XAU/BTC 的完全子集。对应的两份 cleaned 文件在归档前已经不在磁盘上，只移走了空目录。

### 收口核查结论

- 重复/空 MT5 目录已全部移入 `_archive_mt5_duplicates/`：`data_2020_xau_btc`（cleaned 2 + backtest_ready 1）、
  `data_2022_xau_btc`（2 + 1）、`data_xau_earliest`（1 + 1）、`data_2015_xau_btc`（cleaned 与 backtest_ready 均为空目录），
  活跃 `cleaned/`、`backtest_ready/` 下无同名残留。
- 已核查 `data_external_xau_btc` 是 `data_external_xau_btc_xag_eth` 的标的子集：归档回测文件仅含 `BTCUSDT_BINANCE`（18,992 行，与宽表逐值一致）
  与 `XAUUSD_DUKAS`（34,721 行，与宽表逐值一致）；宽表另有 `ETHUSDT_BINANCE`、`XAGUSD_DUKAS` 两个标的。包清单中 `base_package=data_external_xau_btc_xag_eth`。
- `data_2010_xau_btc` 实际起点为 **2018-02-09 08:00 UTC**（BTCUSDc；XAUUSDc 为 2018-06-28 00:00 UTC），目录名中的 2010 不代表数据起点。
- 归档副本未物理删除；与 lake 等值的归档文件（`data_xau_earliest` 的 cleaned/backtest_ready 两份）改为硬链接，仍保留原路径可读。

`us_trend_alerts/cache/` 是代码默认缓存，保留。`__pycache__` 只能通过 `scripts/目录治理_v1.py` 清理。权威业务文件不删除。
