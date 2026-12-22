# 线上成交对拍（parity）

用东京机 `/opt/qinglong6/data/slip/fills.csv`（q6 + q6t 逐笔成交）在回测引擎同窗口重放，
逐笔比对成交价 / 量 / 时刻 / 手续费，偏差超阈值即判定引擎口径漂移。

## 复跑方式

```powershell
.\.venv\Scripts\python.exe parity\fetch.py            # 拉 fills.csv（可选，已有则跳过）
.\.venv\Scripts\python.exe parity\replay_fills.py 2026-12-20
```

`replay_fills.py <UTC 日>`：会对该 UTC 日内所有有成交的币逐个建引擎回放，输出
`parity/data/parity_<day>.csv`（逐笔明细）与汇总判定。

## 口径与无前视设计

- 真实成交落在第 m 分钟 → 在第 m 根 bar **收盘后**按原方向、原数量下市价单，引擎只能在 m+1 根 bar 开盘成交；
- 数据层 `ts_event = close_time`，bar 未走完既不可见也不可成交（配合 `tests/invariants.py` 硬断言）；
- 因此"引擎价 vs 真实价"的差额本质是这 1 分钟内的真实执行摩擦 + 挂单成交在 bar 极值处的结构性差，不是引擎 bug。

## 2026-12-20 结果（UTC 日，7 币 1769 笔，全部重放成功）

| 检查项 | 结果 |
| --- | --- |
| 真实价落在所属 bar [low, high] 内 | **100.00%**（数据对齐无偏） |
| 成交数量一致 | **100.00%** |
| 价差中位数（按方向取号，正=吃亏） | **-3.06 bps**，均值 -8.39 |
| 价差绝对中位 | 39.87 bps，仅为该分钟 bar 振幅（中位 193.3 bps）的 **20.6%** |
| p10 / p90 / 最大 | -93.4 / +75.2 / 461.4 bps |
| 手续费（taker 子集 1649 笔） | 隐含费率差中位 **0.000 bp**，99.8% 落在 ≤1bp |
| 成交时刻 | 引擎晚于真实 中位 34s、p90 55s（1m 粒度预期 0–60s） |

判定：**5 项全 PASS**。12-19（1024 笔）、12-18（749 笔）复跑同样通过数据对齐/数量/价差噪声检查；
两日的手续费偏差由交易所**零费率活动币**造成（见下），非引擎漂移。

## 对拍中纠正的两个真实口径错误

1. **时区**：`fills.csv` 的 `ts_cst` 是北京时间，K 线是 UTC。按 CST 直接比对会整体错位 8 小时，
   首轮结果"真实价落在 bar 区间内仅 1.74%"。改为 `tz_localize("Asia/Shanghai").tz_convert("UTC")`
   并按 **UTC 日**切分后变 100%。按 CST 日切还会漏掉 CST 00:00–07:59 那一截成交（1254/1671）。
2. **费率**：旧口径 taker 4.5bp / maker 3.5bp 与账户实际档位不符。逐笔反推实际扣费为
   **taker 5.0bp / maker 2.0bp**，已改 `core/engine.py`。maker 侧旧口径高估成本 75%，
   对六号这种挂单为主的策略会系统性压低回测收益。

## 已知边界

- 零费率活动：`OUSDT`（12-14/12-17/12-18/12-19）与 12-18 数个新上币种真实扣费 ≈ 0.01bp，
  引擎仍按标准 5/2bp 计，属保守偏差，如需精确需按币按日给费率表。
- 重放统一用市价单，maker 腿（12-20 有 120 笔）必然记 5bp；真实的 2bp maker 成本要等
  第二阶段"限价单重放"（策略挂单价 + bar 穿透判定）才对得上。
- 1m 粒度天花板：价差 20% 振幅是分钟级必然的漂移，要再收紧必须上逐笔（aggTrades/ticks）重放。

---

## 官方示例策略对拍（`parity/official_cmp.py`）

用 NautilusTrader 包自带的官方示例策略 `nautilus_trader.examples.strategies.ema_cross.EMACross`（未改一行）跑我们的数据/引擎，对照我们自己按同样 EMA(10/20) 信号规则写的实现（EMA 用 pandas `ewm(span, adjust=False)` 预先算，不依赖引擎内指标），再给一档裸引擎参照。

```powershell
.\.venv\Scripts\python.exe parity\official_cmp.py BTCUSDT 2026-11
.\.venv\Scripts\python.exe parity\official_cmp.py ETHUSDT 2026-11
```

三种跑法（同一份 1m bars、同一 BarType、同 0.001 手市价单、`close_positions_on_stop=True`）：

| 代号 | 策略 | 引擎装配 |
| --- | --- | --- |
| A `official` | 官方 `EMACross` 原样 | `core.engine.build_engine`（5/2bp、8x、2000U） |
| B `precomp` | 我们的实现（pandas 预计算信号） | 同上 |
| C `vanilla` | 官方 `EMACross` 原样 | 裸 `BacktestEngine`（leverage 1、零费率、2000U） |

### 结果（2026-11，BTCUSDT / ETHUSDT）

| 项目 | BTCUSDT 2026-11 | ETHUSDT 2026-11 |
| --- | --- | --- |
| bars | 43,200 | 43,200 |
| A fills / positions | 4,020 / 2,010 | 4,208 / 2,104 |
| A 净盈亏 | −138.0487 | −4.5153 |
| A 手续费合计 | 136.1028 | 4.0615 |
| B fills / positions / 净盈亏 | 4,020 / 2,010 / −138.0487 | 4,208 / 2,104 / −4.5153 |
| C fills / 净盈亏 | 4,020 / −1.9459 | 4,208 / −0.4538 |

- **A vs B（官方实现 vs 我们实现）**：逐笔成交全部一致 —— 成交时刻 `ts_last`、方向、数量、成交价、流动性角色（TAKER）、是否 reduce_only、手续费逐项相同，**PASS**。
- **A vs C（我们的引擎参数 vs 裸引擎默认）**：逐笔成交序列完全一致，**PASS** —— 费率/杠杆/保证金/精度设置只影响记账与盈亏，不影响撮合路径与成交价。
- **费率核对**：`pnl(A) − pnl(C)` 恰好等于 A 的手续费合计，误差 0.000000（BTC −136.10282 vs 136.10282；ETH −4.06146 vs 4.06146）。
- 首轮 B 少一笔的原因不是逻辑差：B 没写 `on_stop` 的收盘平仓，补上后完全一致；这本身也验证了官方 `close_positions_on_stop=True` 会挂一笔 reduce_only 市价单在最后一根 bar 收盘平掉残仓。

结果文件：`parity/data/official_cmp_<SYMBOL>_<YYYY-MM>.json`。
注意：这不是「跑官方 GitHub 仓库的 pytest 套件」（那是测引擎本身的单测，不随 pip 包发布），而是「官方示例策略在本框架下的输出」与「我们独立实现的同信号」的一致性核对。
