# 引擎变更日志（Review 用）

> 约定：**任何触及引擎/策略代码的提交，必须在同一次 commit 里更新本文件**，新增一条记录。
> 只改文档/数据的提交可选填。新记录放最上面（倒序）。
> 本地已装 `pre-commit` 钩子（源文件 `hooks/pre-commit`）：暂存区改了引擎代码却没动本文件时，git 会直接拒绝提交。

## 覆盖范围（改了这些就必须写日志）

- `core/`（引擎装配、费率、账户口径）
- `data/`（K 线加载、时间戳语义）
- `strategy/`（六号策略逻辑）
- `tests/`（前视不变量等硬断言）
- `parity/*.py`（对拍脚本：属于撮合/记账口径的一部分）
- `smoke_backtest.py`

## 每条记录必须写清

| 字段 | 说明 |
| --- | --- |
| 编号 | `E-001` 递增 |
| 日期 | 提交日 |
| commit | 提交后回填短 hash（或先写 `待回填`，push 前补上） |
| 改动 | 改了哪些文件、哪个函数 |
| 原因 | 为什么改（实盘证据 / 发现的口径错误 / 需求） |
| 口径影响 | 是否影响历史回测结果；影响方向与量级 |
| 验证 | 冒烟结果 + 对拍结果（日期、笔数、判定） |
| Review 要点 | 最需要人复核的 1–3 个点 |

---

## E-008 | 2026-12-22 | `c6da1c1` | chore: 口径冻结基线 v1.0（BASELINE.md + 守卫 tests/test_frozen.py）

- **改动**：
  - 新增 `BASELINE.md`：口径冻结基线 v1.0（引擎/账户、数据/时间、撮合语义、验证基线、已知边界、变更流程）。
  - 新增 `tests/frozen_manifest.json`：冻结常量 + 6 个冻结文件 sha256 + 验证基线数字。
  - 新增 `tests/test_frozen.py`：常量与哈希守卫（`python tests/test_frozen.py` 可独立跑，也可被 pytest 收集）。
  - `README.md` 顶部加冻结声明与 `BASELINE.md` 链接。
- **原因**：用户确认框架口径固定，后续不再改动。
- **口径影响**：无（只新增文档与守卫，未改任何引擎/数据代码）。
- **验证**：`.venv\Scripts\python.exe tests\test_frozen.py` → `PASS —— 常量与 6 个冻结文件哈希全部一致，口径未被改动。`
- **Review 要点**：
  1. 冻结范围是口径承载文件（`core/engine.py`、`data/kline_loader.py`、`tests/invariants.py`、`parity/replay_fills.py`、`parity/official_cmp.py`、`smoke_backtest.py`）；`run_multi.py` / notebook 为运行器，未纳入哈希。
  2. 哈希按当前工作区字节（CRLF）计算；若换行或格式化会触发守卫 FAIL，属预期。
  3. 变更流程见 `BASELINE.md` §6。

## E-007 | 2026-12-22 | `0038539` | test: 官方 EMACross 示例策略对拍（official vs 自实现 vs 裸引擎）

- **改动**：
  - 新增 `parity/official_cmp.py`：直接 import 官方 `nautilus_trader.examples.strategies.ema_cross.EMACross`（不改一行），在 `core.engine.build_engine` + 我们的 1m bars 上跑；对照自己写的 `PrecomputedEmaCross`（信号用 pandas `ewm(span, adjust=False)` 外部预计算，不依赖 `register_indicator_for_bars`）；再加一档裸 `BacktestEngine`（leverage 1、零费率）参照。
  - 新增 `parity/data/official_cmp_{BTCUSDT,ETHUSDT}_2026-11.json`；`parity/README.md` 增加「官方示例策略对拍」章节。
- **原因**：用户要求用官方自带策略跑我们的数据，和我们的同策略输出对一遍（低成本版官方一致性检验，替代编译 Rust 跑官方 pytest）。
- **口径影响**：无（未动 `core/`、`data/`、`strategy/`）。
- **验证**（2026-11 两个币，43,200 bars/币）：
  - BTCUSDT：A(official) 4,020 fills / 2,010 positions / 净 −138.0487 / 费 136.1028；B(precomp) 完全相同；A vs B 逐笔（ts/side/qty/px/liq/reduce_only）全部一致 PASS；A vs C(vanilla) 成交序列也完全一致 PASS；`pnl(A)−pnl(C) = −136.10282` 恰好 = 手续费，误差 0。
  - ETHUSDT：A 4,208 fills / 2,104 positions / 净 −4.5153 / 费 4.0615；B 相同 PASS；C 成交一致 PASS；`pnl 差 −4.06146 == 手续费`。
  - 排查记录：B 首轮少 1 笔，是 B 漏写 `on_stop` 的 `close_positions_on_stop` 平仓（最后一根 bar 一笔 reduce_only BUY），补上后 4,020/4,020 一致；顺带确认官方 EMA 与 pandas `ewm(adjust=False)` 数值完全相等、初始化在第 `period` 根。
- **Review 要点**：
  1. 「官方一致」的边界：本对拍证明的是官方示例策略 + 本框架数据/引擎的输出与独立实现的同信号逐笔一致、且引擎参数只影响记账不影响撮合；**没有**跑官方仓库 pytest（需 Rust 编译，测的是 Nautilus 自身）。
  2. 官方 `EMACross` 的 `request_bars=False`、`subscribe_trade_ticks=False` 是在对拍配置里关掉的（回测态不需要），策略源码未改。
  3. 对照组 C 用零费率 instrument 副本 `make_zero_fee_instrument`，其余字段与 `make_instrument` 相同。

## E-006 | 2026-12-22 | `ea39c3b` | feat: 回测器支持任意日期区间（--start/--end，别名 --data-start/--data-end）

- **改动**：
  - `run_multi.py`：
    - 新增 `_parse_bound()`、`months_between()`：把 `YYYY-MM-DD` / `YYYY-MM` 区间换算成覆盖月份列表 + UTC 闭区间边界（自动跨月取数）。
    - `run_symbol(..., start_ts=None, end_ts=None)`：加载月份后按 `ts` 裁剪到闭区间；区间内无数据报错；返回 dict 新增 `range` 字段。
    - `run_universe(..., start_ts=None, end_ts=None)`：透传裁剪边界。
    - CLI 新增 `--start/--data-start`、`--end/--data-end`（日期区间，优先于 `--months`）；只给一端时另一端取数据目录的首/末月；输出文件名 tag 改为 `ma_cross_<start>_<end>.csv`。
  - `notebooks/quickstart.ipynb`：cell1 新增 `START / END` 两个变量，全 notebook（单币回测、累计曲线、多进程命令、结果读回）统一由它们控制。
  - `README.md`：补日期区间用法与参数说明。
- **原因**：用户要求「可以任意输入 data-start 和 data-end 控制月份区间，测近几个月」，当时只有整月 `--months`。
- **口径影响**：无（仅截取样本区间，撮合/费率/时间语义未动；整月全量模式的输出与 E-005 完全一致）。
- **验证**：
  - `--start 2026-11-20 --end 2026-11-25 --symbols BTCUSDT,ETHUSDT`：bars=17,280（6 天 × 1440 × 2）✓，380 回合，0 违例。
  - `--data-start 2026-10-25 --data-end 2026-11-03 --symbols BTCUSDT`：months=['2026-10','2026-11']，bars=14,400（10 天 × 1440）✓，295 回合，0 违例。
  - `nbconvert --execute` 整本 quickstart 跑通。
- **Review 要点**：
  1. 区间语义：两端**含端点**、UTC 自然日；`YYYY-MM` 作 end 时取到该月最后一毫秒。
  2. 只给一端时的默认另一端（数据目录首月/末月）是否接受；
  3. 区间模式下 `list_symbols` 仍要求币种在区间覆盖的每个月都有 zip（各月完整），部分新币会被排除。

## E-005 | 2026-12-22 | `4369c8f` | feat: JupyterLab + 1m 双均线示范策略 + 全池多进程回测

- **改动**：
  - 新增 `strategy/simple_ma_cross.py`：1m 双均线金叉做多 / 死叉平多（fast=10, slow=30，固定数量市价单，仅做多）。
  - 新增 `run_multi.py`：全池多进程回测运行器（`ProcessPoolExecutor`，按币种分片，默认 CPU 核数），输出 `results/ma_cross_<月份>.csv`。
  - 新增 `notebooks/quickstart.ipynb`：JupyterLab 交互入口（单币回测 + 累计盈亏图 + 全池多进程调用）。
  - `requirements.txt` 加 `jupyterlab>=4.0`、`matplotlib>=3.8`；`.gitignore` 加 `.ipynb_checkpoints/`。
- **原因**：用户要求在本地用 `data/一分钟K线_全币池近一年`（529 币 × 23 个月）搭建 JupyterLab 在线写策略环境，并配一个最简单的分钟级策略、每次运行多进程加速。
- **口径影响**：无（示范策略，不涉及六号基线口径）；每币按首根收盘价折算约 20 USDT 名义的固定数量（`min(max(round(20/close,3),0.001),1e6)`），仅为本 demo 规避最小名义额限制。
- **验证**：
  - 单币 BTCUSDT 2026-11：899 回合，PnL −73.47 U（5bp taker 手续费），不变量 0 违例；
  - 20 币试跑（16 进程）：20/20 成功，15,765 回合，0 违例，用时 63 s；
  - notebook `nbconvert --execute` 全流程通过；
  - 修复过一个 bug：平仓信号覆盖了 `_entry_signal_ts`，导致 1792 回合全报"成交早于信号"；已改为仅开仓时写 signal_ts（修后 0 违例）。
- **Review 要点**：
  1. `strategy/simple_ma_cross.py` 的 `on_bar` / `on_order_filled` 状态机与 `_pending` 锁；
  2. `run_multi.py` 的进程分片与逐币 summary（`with_rounds` 仅 notebook 单币用）；
  3. 多进程不是多线程的原因（Nautilus 引擎单例 + GIL）。

## E-004 | 2026-12-22 | `71a6bfc` | chore: 忽略本地 策略池/ 与 K线数据目录

- **改动**：`.gitignore` 追加 `策略池/`、`data/一分钟K线_全币池近一年/`。
- **原因**：本地备份与 K 线数据体积大、可重新获取，不入库。
- **口径影响**：无。
- **验证**：`git status -sb` 干净。
- **Review 要点**：无。

## E-002 | 2026-12-22 | `c31ff0f` | chore: 对拍日包 zip 不进 git

- **改动**：`.gitignore` 追加 `parity/data/*.zip`；`git rm --cached` 移除 20 个已入库的日包 zip（工作区文件保留）。
- **原因**：日包是外部公开数据，体积大且可重新下载，不应进版本库；`fills.csv` 与逐笔明细继续保留以便复核。
- **口径影响**：无，纯仓库管理。
- **验证**：`git status --short` 干净；`git ls-files parity/data` 只剩 4 个 csv。
- **Review 要点**：无需复核代码；确认 zip 文件仍在本地磁盘（仅取消跟踪）。

## E-001 | 2026-12-22 | `1cae7d0` | parity: 一阶段对拍跑通 + 两处口径修正

- **改动**：
  - `parity/replay_fills.py`：`ts_cst` 由北京时间 `tz_localize("Asia/Shanghai").tz_convert("UTC")`；按 **UTC 日**切分（原按 CST 日切漏 00:00–07:59 共 187 笔）；新增 `real_maker` 透传、taker 子集隐含费率差（bp）统计、5 项 PASS/FAIL 判定。
  - `core/engine.py`：`FEE_TAKER 0.00045 → 0.0005`，`FEE_MAKER 0.00035 → 0.0002`。
  - `parity/README.md`、`README.md`：对拍结论、已知边界、待办更新。
  - `data/`：补齐 12-18/12-19/12-20 缺失日包。
- **原因**：
  1. 首轮对拍"真实价落在 bar 区间内"仅 1.74%、价差中位 815bps —— 排查为 CST/UTC 错位 8 小时，非引擎 bug。
  2. 逐笔反推东京机 fills.csv（2026-12-04→12-22，6460 笔）实际扣费：taker 5.0bp、maker 2.0bp，与旧脚本 4.5/3.5bp 不符；maker 侧旧口径高估成本 75%，系统性压低挂单为主的六号回测收益。
- **口径影响**：**有**。① 费率改为实盘档位后，单笔探针 PnL 由 −0.0515 U 变 −0.0592 U（taker 5bp）；历史回测结果若用旧费率需按新费率重算结论。② 时间语义从现在起固定为"bar 收盘后下单，下一根开盘成交"。
- **验证**：冒烟 `BTCUSDT 2026-11` 43200 bars、2 条不变量 0 违例；对拍 2026-12-20 1769 笔 5/5 PASS（区间 100%、数量 100%、价差中位 −3.06bps = 振幅 20.6%、taker 费率差中位 0.000bp、时刻中位晚 34s）；12-19、12-18 数据对齐/数量/噪声检查同等通过。
- **Review 要点**：
  1. `core/engine.py` 费率常量 → 是否认可按实盘档位 5/2bp 作为回测基准；
  2. `parity/replay_fills.py` 时区转换与 UTC 日切分两处；
  3. 已知边界：零费率活动币（OUSDT 等）引擎仍按 5/2bp 计（保守偏差）；maker 腿待二阶段限价单重放才能对上 2bp。

## E-000 | 2026-12-22 | `0b656c9` | init: NautilusTrader 1.231 骨架 + 冒烟通过

- **改动**：新建 `data/kline_loader.py`、`core/engine.py`、`tests/invariants.py`、`smoke_backtest.py`、`strategy/README.md`、`parity/README.md`、`README.md`、`requirements.txt`、`.gitignore`。
- **原因**：旧回测链路多次口径漂移并出现前视出场，改用 NautilusTrader 当撮合/事件裁判层，策略逻辑自写。
- **口径影响**：初始基线。`ts_event = close_time`；taker/maker 初值 4.5/3.5bp（已在 E-001 修正）；起始权益 2,000,000（10^6 精度 = 2000 U）、8x。
- **验证**：BTCUSDT 2026-11 43,200 bars，1 笔探针往返，不变量 2 条 0 违例，PnL −0.0515 U（按旧费率）。
- **Review 要点**：目录结构、铁律 4 条、起始资金与杠杆设定。