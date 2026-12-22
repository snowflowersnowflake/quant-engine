# 口径冻结基线 v1.0（2026-12-22）

> **声明**：本文件列出的口径是回测框架的唯一基线，**后续不再改动**。
> 冻结守卫：`tests/test_frozen.py`（读 `tests/frozen_manifest.json`），一条命令即可验证口径未被悄悄动过：
>
> ```powershell
> .venv\Scripts\python.exe tests\test_frozen.py
> ```
>
> 输出 `PASS —— 常量与 6 个冻结文件哈希全部一致` 即口径完整。

## 1. 引擎与账户口径（`core/engine.py`）

| 项目 | 冻结值 | 说明 |
| --- | --- | --- |
| 交易所/venue | `BINANCE` | `VENUE = Venue("BINANCE")` |
| 订单管理系统 | `OmsType.NETTING` | 单账户净持仓 |
| 账户类型 | `AccountType.MARGIN` | |
| 基础货币 | `USDT` | |
| 起始权益 | `2_000_000`（10^6 精度，即 2000 U） | `START_BALANCE` |
| 默认杠杆 | `8x` | `default_leverage=8` |
| 初始保证金率 / 维持保证金率 | `0.125` / `0.05` | `margin_init` / `margin_maint` |
| **taker 手续费** | **5.0 bp**（`0.0005`） | `FEE_TAKER`，实盘 fills.csv 逐笔反推 90% 分位 |
| **maker 手续费** | **2.0 bp**（`0.0002`） | `FEE_MAKER`，同上；旧口径 4.5/3.5bp 已废止 |
| 最小名义价值 | `5 USDT` | `min_notional` |
| 最大数量 | `1_000_000` | `max_quantity` |
| 标的形式 | `CryptoPerpetual`（U 本位永续） | `{SYM}-PERP.BINANCE` |
| 数量精度 / 最小下单量 | `size_precision=3` / `lot_size=0.001` | |
| 价格精度 / tick | 由 `run_multi.infer_price_precision` 读原始 CSV 前 500 行推断（2~8 位），`tick_size = 10^-精` | |

## 2. 数据与时间口径（`data/kline_loader.py`）

| 项目 | 冻结值 |
| --- | --- |
| 数据源 | 币安 1m K 线 zip：`<SYM>-1m-<YYYY-MM>.zip`；查找顺序 `C:\Users\29331\ql_zips` → `data\一分钟K线_全币池近一年`（529 币，2025-01 ~ 2026-11） |
| 去重/排序 | 按 `open_time` 去重、升序 |
| 时间基准 | **全程 UTC**（`pd.to_datetime(open_time, unit="ms", utc=True)`） |
| **bar 时间戳语义** | `ts_event = ts_init = close_time`（**bar 收盘时刻**；bar 走完之前既不可见也不可成交） |
| 价格/数量写 Bar | `Price(..., price_precision)` / `Quantity(..., size_precision=3)` |
| 日期区间 | `--start/--end`（别名 `--data-start/--data-end`）：UTC 自然日、两端含端点、自动跨月裁剪 |

## 3. 撮合与成交语义

| 项目 | 冻结值 |
| --- | --- |
| FillModel | Nautilus 默认 `FillModel(prob_fill_on_limit=1.0, prob_slippage=0.0)` |
| 显式滑点 | **0**（模型不叠加 tick 偏移） |
| 延迟模型 | `None`（零延迟） |
| 市价单成交价 | 第 m 根 bar 收盘出信号 → **第 m+1 根 bar 开盘价成交** |
| 限价单 | bar 的 high/low 穿透即成交（触碰必成，不排队） |
| 收盘平仓 | `close_positions_on_stop=True` → 最后一根 bar 挂 reduce_only 市价单平残仓 |
| 隐含摩擦 | 无模型滑点；真实摩擦 = 次根开盘 vs 真实成交价的漂移（对拍实测：中位 −3.06 bps、绝对中位 39.87 bps ≈ 1m 振幅 193.3 bps 的 20.6%） |

## 4. 不变量与验证基线

| 项目 | 冻结要求 |
| --- | --- |
| 前视不变量（`tests/invariants.py`） | `signal_ts <= entry_ts`、`entry_ts < exit_ts`、层出场不早于入场、决策不用未来 bar；**违例数必须为 0**，否则结果作废 |
| 冒烟（`smoke_backtest.py BTCUSDT 2026-11`） | 43,200 bars，1 笔探针往返，违例 0，PnL −0.0592 U（taker 5bp） |
| 实盘对拍（`parity/replay_fills.py 2026-12-20`） | 7 币 1769 笔，5 项全 PASS：真实价落 bar 内 100%、数量一致 100%、taker 费率差中位 0.000bp、价差中位 −3.06bps、引擎晚于真实中位 34s |
| 官方示例对拍（`parity/official_cmp.py`） | BTCUSDT 2026-11：4,020 fills / 2,010 positions / 净 −138.0487 / 费 136.1028；ETHUSDT 2026-11：4,208 fills / 2,104 positions / 净 −4.5153 / 费 4.0615；official vs precomp 逐笔一致 PASS；official vs 裸引擎成交一致且 `pnl 差 == 手续费` 误差 0 |
| 冻结文件 sha256 | 见 `tests/frozen_manifest.json`（`core/engine.py`、`data/kline_loader.py`、`tests/invariants.py`、`parity/replay_fills.py`、`parity/official_cmp.py`、`smoke_backtest.py`） |

## 5. 已知边界（冻结时已明确、不视为 bug）

1. **无资金费率**：引擎未扣 funding（持仓周期短、影响小；若后续测长持仓策略需另议版本）。
2. **maker 腿按 taker 5bp 计**：限价单重放（真实 2bp maker 成本 + 队列位置）未实现；当前统一按市价 taker 记，属保守偏差。
3. **零费率活动币**：交易所活动期实际扣费 ≈ 0，引擎仍按 5/2bp 计（保守偏差）。
4. **1m 粒度天花板**：滑点/成交时点误差 ~40bps 绝对中位是分钟级必然，要更精细须上逐笔数据。
5. **多进程**：每进程一个引擎（Nautilus 单例 + GIL）；`run_multi.py` 为运行器，改它不影响本冻结口径（口径由 `core/engine.py` 与 `data/kline_loader.py` 锁定）。

## 6. 口径变更流程（唯一合法路径）

1. 写 `CHANGELOG.md` 新条目（编号递增：E-0xx），写清改动/原因/口径影响/验证/Review 要点；
2. 重跑三项验证，必须全 PASS：`smoke_backtest.py` → `parity/replay_fills.py 2026-12-20` → `parity/official_cmp.py BTCUSDT 2026-11`；
3. 更新 `tests/frozen_manifest.json`（常量 + sha256 + verification_baseline）并把本文件版本号 +0.1；
4. `git tag` 新基线；`tests/test_frozen.py` 必须 PASS 后提交推送。

**没走这个流程的改动 = 口径漂移，结果作废。**