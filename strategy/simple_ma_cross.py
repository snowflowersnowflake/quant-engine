"""最简单的分钟级示范策略：1m 双均线金叉/死叉（长仓版）。

定位：**仅用于验证 NautilusTrader 引擎链路与多进程回测的可跑通性**，不是六号策略，
不要拿它的收益数字做任何策略结论。

规则（全部在 1m bar 收盘回调 on_bar 里决定）：
- 快线 SMA(fast) 上穿慢线 SMA(slow)：市价买入固定数量 qty（taker）；
- 快线下穿慢线：市价平掉全部多仓；
- 同时只允许持有一笔多仓；没有止损/止盈/加仓，逻辑刻意压到最小。

前视安全：只用「截至当前这根已收盘 bar」的收盘价；下单发生在当前 bar 收盘之后，
引擎只会在下一根 bar 开盘成交（数据层 ts_event=收盘时刻，见 data/kline_loader.py）。
"""

from __future__ import annotations

from collections import deque

from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy


class SimpleMaCross(Strategy):
    """1m 双均线金叉做多 / 死叉平多。"""

    def __init__(
        self,
        bar_type: BarType,
        fast: int = 10,
        slow: int = 30,
        qty: float = 0.001,
        qty_precision: int = 3,
    ):
        super().__init__()
        if fast >= slow:
            raise ValueError("fast 必须小于 slow")
        self.bar_type = bar_type
        self.fast = fast
        self.slow = slow
        self.qty = qty
        self.qty_precision = qty_precision

        self._closes: deque[float] = deque(maxlen=slow)
        self._prev_fast: float | None = None
        self._prev_slow: float | None = None

        self._pending = False          # 是否有在途订单
        self._pos_qty = 0.0            # 当前持多数量
        self._entry_px = 0.0
        self._entry_ts = 0
        self._entry_comm = 0.0
        self._entry_signal_ts = 0

        self.rounds: list[dict] = []   # 每笔完整往返（供不变量断言 / 统计）
        self.signals = 0               # 产生的信号数

    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    # ------------------------------------------------------------------ #
    def on_bar(self, bar) -> None:
        self._closes.append(float(bar.close))
        if len(self._closes) < self.slow:
            return

        closes = list(self._closes)
        fast_ma = sum(closes[-self.fast:]) / self.fast
        slow_ma = sum(closes) / self.slow

        if self._prev_fast is not None and not self._pending:
            cross_up = self._prev_fast <= self._prev_slow and fast_ma > slow_ma
            cross_dn = self._prev_fast >= self._prev_slow and fast_ma < slow_ma

            if cross_up and self._pos_qty == 0.0:
                self._signal_and_submit(bar, OrderSide.BUY)
            elif cross_dn and self._pos_qty > 0.0:
                self._signal_and_submit(bar, OrderSide.SELL)

        self._prev_fast, self._prev_slow = fast_ma, slow_ma

    def _signal_and_submit(self, bar, side: OrderSide) -> None:
        self.signals += 1
        if side == OrderSide.BUY:
            # 只在开仓信号时记录 signal_ts；平仓信号不能覆盖它（否则会被判"成交早于信号"）
            self._entry_signal_ts = int(bar.ts_event)
        self._pending = True
        if side == OrderSide.BUY:
            self.submit_order(
                self.order_factory.market(
                    instrument_id=self.bar_type.instrument_id,
                    order_side=OrderSide.BUY,
                    quantity=Quantity(self.qty, self.qty_precision),
                    time_in_force=TimeInForce.IOC,
                )
            )
        else:
            # 平多：卖出当前持仓量
            self.submit_order(
                self.order_factory.market(
                    instrument_id=self.bar_type.instrument_id,
                    order_side=OrderSide.SELL,
                    quantity=Quantity(self._pos_qty, self.qty_precision),
                    time_in_force=TimeInForce.IOC,
                )
            )

    # ------------------------------------------------------------------ #
    def on_order_filled(self, event) -> None:
        self._pending = False
        px = float(event.last_px)
        qty = float(event.last_qty)
        comm = float(event.commission)
        ts = int(event.ts_event)

        if self._pos_qty == 0.0:
            # 开仓
            self._pos_qty = qty
            self._entry_px = px
            self._entry_ts = ts
            self._entry_comm = comm
        else:
            # 平仓
            gross = (px - self._entry_px) * self._pos_qty
            net = gross - self._entry_comm - comm
            self.rounds.append(
                {
                    "key": f"{self.bar_type.instrument_id.symbol}@{self._entry_ts}",
                    "signal_ts": self._entry_signal_ts,
                    "entry_ts": self._entry_ts,
                    "exit_ts": ts,
                    "entry_px": self._entry_px,
                    "exit_px": px,
                    "qty": self._pos_qty,
                    "pnl": net,
                }
            )
            self._pos_qty = 0.0
            self._entry_px = 0.0
            self._entry_ts = 0
            self._entry_comm = 0.0

    def on_order_rejected(self, event) -> None:
        self._pending = False

    def on_event(self, event) -> None:
        # 订单被拒/撤单也要释放 pending 锁，避免策略卡死
        etype = type(event).__name__
        if etype in ("OrderRejected", "OrderCanceled", "OrderExpired"):
            self._pending = False