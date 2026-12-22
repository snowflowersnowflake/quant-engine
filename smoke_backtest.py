"""冒烟回测：验证"数据加载 → 引擎回放 → 撮合记账 → 不变量断言"整条链路通。

这里**不放六号策略逻辑**——策略由我们自己写（见 strategy/），
本脚本只用一个最小往返探针策略来证明引擎管线与口径可用。
用法：
    .venv\\Scripts\\python.exe smoke_backtest.py BTCUSDT 2026-11
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from nautilus_trader.model.data import BarType
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import StrategyId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy

from core.engine import VENUE, build_engine
from data.kline_loader import frame_to_bars, load_1m_frame
from tests.invariants import check_no_lookahead


class RoundTripProbe(Strategy):
    """最小探针：第 N 根 bar 收盘后市价开多，持有 M 根后市价平仓。

    只为验证撮合与记账语义，不代表任何策略口径。
    """

    def __init__(self, bar_type: BarType, entry_after: int = 50, hold_bars: int = 10, qty: float = 0.001):
        super().__init__()
        self.bar_type = bar_type
        self.entry_after = entry_after
        self.hold_bars = hold_bars
        self.qty = qty
        self.count = 0
        self.entry_ts: int | None = None
        self.signal_ts: int | None = None
        self.rounds: list[dict] = []

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    def on_bar(self, bar) -> None:
        self.count += 1
        if self.entry_ts is None and self.count == self.entry_after:
            self.signal_ts = bar.ts_event
            self.submit_order(
                self.order_factory.market(
                    instrument_id=self.bar_type.instrument_id,
                    order_side=OrderSide.BUY,
                    quantity=Quantity(self.qty, 3),
                    time_in_force=TimeInForce.GTC,
                )
            )
            return
        if self.entry_ts is not None and self.count == self.entry_after + self.hold_bars:
            self.close_all_positions(self.bar_type.instrument_id)
            self.rounds.append(
                {
                    "key": f"{self.bar_type.instrument_id.symbol}@{self.entry_ts}",
                    "signal_ts": self.signal_ts,
                    "entry_ts": self.entry_ts,
                    "exit_ts": bar.ts_event,
                }
            )
            self.entry_ts = None

    def on_order_filled(self, event) -> None:
        if self.entry_ts is None:
            self.entry_ts = event.ts_event


def main() -> None:
    symbol = sys.argv[1] if len(sys.argv) > 1 else "BTCUSDT"
    month = sys.argv[2] if len(sys.argv) > 2 else "2026-11"

    bar_type = BarType.from_str(f"{symbol}-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")
    df = load_1m_frame(symbol, month)
    bars = frame_to_bars(df, bar_type, price_precision=2, size_precision=3)
    print(f"[数据] {symbol} {month} bars={len(bars)}  首={df['ts'].iloc[0]}  末={df['ts'].iloc[-1]}")

    engine = build_engine(symbol)
    engine.add_data(bars)
    strategy = RoundTripProbe(bar_type)
    engine.add_strategy(strategy)
    engine.run()

    rep = check_no_lookahead(strategy.rounds)
    print(f"[不变量] 检查 {rep.checked} 条，违例 {len(rep.violations)}")
    rep.raise_if_failed()

    print(f"[回合] {len(strategy.rounds)} 笔探针往返")
    account = engine.portfolio.account(VENUE)
    print(f"[期末权益] {account.balance_total(USDT)}")
    try:
        print(engine.portfolio.analyzer.get_performance_stats_pnls())
    except Exception as e:  # 统计接口随版本变化时不影响主链路验证
        print(f"[统计跳过] {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
