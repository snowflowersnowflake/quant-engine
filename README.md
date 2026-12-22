# 开源回测框架（NautilusTrader 裁判层 + 六号自有策略）

目标：根治"每次回测引擎口径不一致 / 前视出场"问题。
**NautilusTrader 只作为数据回放、撮合、订单生命周期与记账的事件引擎，不使用它的现成策略模板；六号策略逻辑自己写。**

> **口径已冻结 v1.0（2026-12-22）**：见 [`BASELINE.md`](BASELINE.md)。守卫脚本 `tests/test_frozen.py`（校验常量 + 冻结文件 sha256）。任何口径变更须按 `BASELINE.md` §6 流程走。

## 环境

- Python 3.13（本机），虚拟环境 `.venv`
- 安装：`.venv\Scripts\python.exe -m pip install -r requirements.txt`
- 已验证版本：nautilus_trader 1.231.0（cp313 win_amd64 原生 wheel，无需 WSL/Docker）

## 数据

1 分钟 K 线 zip（币安 `open_time,open,high,low,close,volume,...` 表头），按 `<SYM>-1m-<YYYY-MM>.zip` 命名。
加载器按顺序查找：

1. `C:\Users\29331\ql_zips`
2. `C:\Users\29331\Desktop\量化人机协同\data\一分钟K线_全币池近一年`

## 目录

```
data/kline_loader.py     1m zip -> Bar；ts_event 用 bar 收盘时刻，杜绝隐性前视
core/engine.py           引擎/标的/账户/费率装配（费率等口径常量只改这里）
tests/invariants.py      前视偏差硬断言：成交不早于信号、出场不早于入场、决策不用未来 bar
strategy/                六号自有策略（待迁移，唯一策略逻辑来源）
parity/                  线上 fills.csv 对拍（已跑通，结论见 parity/README.md）
smoke_backtest.py        管线冒烟：BTCUSDT 2026-11 一个最小往返探针
```

## 运行冒烟

```powershell
.venv\Scripts\python.exe smoke_backtest.py BTCUSDT 2026-11
```

预期：43200 根 bar，1 笔探针往返，不变量违例 0，期末权益扣 taker 手续费。

## JupyterLab 与全池多进程回测

```powershell
# 启动（notebook-dir 指向框架根；内核选 Quant Engine (.venv)）
.venv\Scripts\python.exe -m jupyter lab --notebook-dir="C:\Users\29331\Desktop\量化人机协同\开源回测框架"
```

- `notebooks/quickstart.ipynb`：单币回测 + 累计盈亏图 + 全池多进程调用示例
- `strategy/simple_ma_cross.py`：1m 双均线（10/30）示范策略（仅做多，非六号策略）
- `run_multi.py`：全池多进程回测（按币种分片，默认 16 进程）

```powershell
.venv\Scripts\python.exe run_multi.py --months 2026-11 --workers 16              # 全池（整月）
.venv\Scripts\python.exe run_multi.py --months 2026-11 --limit 20 --workers 16   # 先跑 20 个
.venv\Scripts\python.exe run_multi.py --months 2026-10,2026-11 --symbols BTCUSDT,ETHUSDT

# 任意日期区间（YYYY-MM-DD 或 YYYY-MM，含端点，自动跨月取数并裁剪；别名 --data-start/--data-end）
.venv\Scripts\python.exe run_multi.py --start 2026-08-01 --end 2026-11-30 --workers 16   # 近四个月全池
.venv\Scripts\python.exe run_multi.py --start 2026-10-15 --end 2026-11-15 --limit 50     # 跨月半月
```

结果落 `results/ma_cross_<月份>.csv`（整月）或 `results/ma_cross_<start>_<end>.csv`（区间）；
一币一行：symbol/trades/pnl/win_rate/violations/...。`--start/--end` 优先于 `--months`，只给一端时另一端取数据目录首/末月。
Notebook 里改 cell1 的 `START` / `END` 两个变量即可，全本联动。
数据源默认 `data/一分钟K线_全币池近一年`（529 币，2025-01 ~ 2026-11），`--zip-root` 可改。

> 为什么用多进程：NautilusTrader 一个进程只能有一个引擎实例（全局单例），且 Python 回调受 GIL 限制；
> 所以按币种分片到多个子进程，16 核并行。

## 铁律

1. 任何成交时刻 >= 信号 bar 收盘时刻；
2. 任何层 exit_ts > entry_ts，跑完自动断言，违例即结果作废；
3. t 时刻只读 <= t 的数据，指标预热用历史段，禁止回看整段数组；
4. 口径变更后必须用东京机真实成交窗口（`data/slip/fills.csv`）做线上对拍。
5. **每次提交只要动了引擎/策略代码，必须在同一 commit 里更新 `CHANGELOG.md`**（新增一条 E-xxx 记录：改动/原因/口径影响/验证/Review 要点），否则 pre-commit 钩子直接拒绝提交。

## 变更日志与 review 流程

- 日志文件：`CHANGELOG.md`（倒序，新记录在最上面，含字段模板）。
- 门禁钩子：`hooks/pre-commit`，已装到 `.git/hooks/pre-commit`；暂存区含 `core/ data/ strategy/ tests/ parity/*.py smoke_backtest.py` 而没改 `CHANGELOG.md` 时拒绝提交。
  换机器/重 clone 后执行一次：`Copy-Item hooks\pre-commit .git\hooks\pre-commit -Force`。
- 远端：`https://github.com/snowflowersnowflake/quant-engine.git`（`origin`，分支 `main`）。
- 提交信息格式：`<类型>: <一句话改动> | E-xxx`，例如 `fix: 费率改为实盘档位 | E-001`。

## 费率口径（已按实盘校准）

逐笔反推东京机 fills.csv 实际扣费（2026-12-04→12-22，6460 笔）：**taker 5.0bp / maker 2.0bp**。
旧脚本的 4.5/3.5bp 不符账户档位（maker 侧高估成本 75%），已按实盘修正 `core/engine.py`。
少数币存在交易所零费率活动（真实扣费≈0.01bp），引擎仍按标准 5/2bp 计，属保守。

## 对拍结论（2026-12-20，7 币 1769 笔）

数据对齐 100%、数量一致 100%、价差中位 -3.06bps 且仅为分钟振幅 20.6%、
taker 隐含费率差中位 0.000bp、成交时刻中位晚 34s → 5 项判定全 PASS。
细节与已知边界见 `parity/README.md`。

## 待办

- [ ] 迁移六号首仓/加仓/冷却/选池逻辑到 `strategy/`（逐函数对齐线上 v7.7.x）
- [ ] 多币并行：按币分片多进程，合并回合流（沿用 16 核分片方式，参数走环境变量）
- [x] `parity/`：fills.csv 同窗口逐笔比价/量/时刻（一阶段已 PASS）
- [ ] 对拍二阶段：限价单重放（maker 腿记 2bp）+ 逐笔 aggTrades/ticks 窗口收紧滑点
- [ ] 资金费、滑点模型（ticks aggTrades 窗口）接入
- [ ] 零费率活动币的按币按日费率表（若需精确）
