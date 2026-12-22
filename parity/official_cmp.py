"""官方示例策略对拍：nautilus_trader.examples.strategies.ema_cross.EMACross。

目的：验证「我们的数据层 + 引擎装配」在运行官方现成策略时，结果与
「我们自己按同样信号逻辑实现、走同一引擎」完全一致（逐笔成交核对），
同时给出「裸引擎（Nautilus 全默认：1x、零费率）」的参照，量化费率/杠杆口径的影响。

跑法：
    .venv\\Scripts\\python.exe parity\\official_cmp.py [SYMBOL] [YYYY-MM]

三种跑法（同一份 bars、同一个 BarType、同一份 EMA(10/20) 信号规则）：
  A official  : 官方 EMACross 原样 + 我们的 build_engine（5/2bp、8x、2000U）
  B precomp   : 我们的实现（pandas ewm(adjust=False) 预先算 EMA 和信号，不依赖引擎内指标）
                + 同样的 build_engine
  C vanilla   : 官方 EMACross + 裸 BacktestEngine（leverage 1、零费率、2000U），
                只用于证明撮合/成交序列不受我们的引擎参数影响（PnL 差额应 == 手续费）

输出：parity/data/official_cmp_<SYMBOL>_<YYYY-MM>.json
"""

from __future__ import annotations

import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.examples.strategies.ema_cross import EMACross, EMACrossConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Currency, Money, Price, Quantity
from nautilus_trader.trading.strategy import Strategy

from core.engine import VENUE, build_engine, make_instrument
from data.kline_loader import frame_to_bars, load_1m_frame
from run_multi import infer_price_precision

ZIP_ROOT = ROOT / "data" / "一分钟K线_全币池近一年"
OUT_DIR = ROOT / "parity" / "data"
FAST, SLOW = 10, 20
TRADE_SIZE = Decimal("0.001")


# --------------------------------------------------------------------------- #
# B：我们的实现（信号预先用 pandas 算好，策略只做执行；不调用引擎内置指标）
# --------------------------------------------------------------------------- #
class PrecomputedEmaCross(Strategy):
    """与官方 EMACross 相同的信号规则，但 EMA 用 pandas ewm(adjust=False) 在外部算好。

    官方规则：fast_ema >= slow_ema -> 目标持多；否则目标持空；
    翻转时先 close_all_positions 再下新仓；两指标初始化（各满 period 根）后才开始。
    """

    def __init__(self, instrument_id: InstrumentId, bar_type: BarType,
                 signals: dict[int, int], trade_size: Decimal = TRADE_SIZE):
        super().__init__()
        self.instrument_id = instrument_id
        self.bar_type = bar_type
        self.signals = signals
        self.trade_size = trade_size

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    def on_stop(self) -> None:
        # 与官方 EMACross(on_stop: cancel_all_orders + close_all_positions(reduce_only=True)) 对齐
        self.cancel_all_orders(self.instrument_id)
        self.close_all_positions(self.instrument_id, reduce_only=True)

    def _market(self, side: OrderSide) -> None:
        self.submit_order(
            self.order_factory.market(
                instrument_id=self.instrument_id,
                order_side=side,
                quantity=Quantity(self.trade_size, 3),
                time_in_force=TimeInForce.GTC,
            )
        )

    def on_bar(self, bar) -> None:
        target = self.signals.get(bar.ts_event)
        if target is None:
            return
        if bar.is_single_price():
            return
        iid = self.instrument_id
        if target > 0:
            if self.portfolio.is_flat(iid):
                self._market(OrderSide.BUY)
            elif self.portfolio.is_net_short(iid):
                self.close_all_positions(iid)
                self._market(OrderSide.BUY)
        else:
            if self.portfolio.is_flat(iid):
                self._market(OrderSide.SELL)
            elif self.portfolio.is_net_long(iid):
                self.close_all_positions(iid)
                self._market(OrderSide.SELL)


def build_signals(df: pd.DataFrame, bars: list, fast: int = FAST, slow: int = SLOW) -> dict[int, int]:
    """逐 bar 预计算目标方向：+1 多 / -1 空；两 EMA 未同时初始化前不出信号。"""
    cl = df["close"].astype(float)
    ef = cl.ewm(span=fast, adjust=False).mean()
    es = cl.ewm(span=slow, adjust=False).mean()
    out: dict[int, int] = {}
    # bars[i] 与 df.iloc[i] 对齐（同一份 loader 输出）；前 slow-1 根（0-based）指标未就绪
    for i, bar in enumerate(bars):
        k = i + 1  # 第 k 个输入
        if k < slow:
            continue
        out[bar.ts_event] = 1 if ef.iloc[i] >= es.iloc[i] else -1
    return out


# --------------------------------------------------------------------------- #
# 引擎装配
# --------------------------------------------------------------------------- #
def make_zero_fee_instrument(symbol: str, price_precision: int, tick_size: float, lot_size: float,
                             venue: Venue = VENUE) -> CryptoPerpetual:
    """裸引擎对照用：除费率=0 外与 core.engine.make_instrument 完全一致。"""
    return CryptoPerpetual(
        instrument_id=InstrumentId(Symbol(f"{symbol}-PERP"), venue),
        raw_symbol=Symbol(symbol),
        base_currency=Currency.from_str(symbol.replace("USDT", "")),
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=price_precision,
        size_precision=3,
        price_increment=Price(tick_size, price_precision),
        size_increment=Quantity(lot_size, 3),
        multiplier=Quantity(1, 0),
        lot_size=Quantity(lot_size, 3),
        max_quantity=Quantity(1_000_000, 3),
        min_quantity=Quantity(lot_size, 3),
        max_notional=None,
        min_notional=Money(5, USDT),
        max_price=Price(1_000_000, price_precision),
        min_price=Price(tick_size, price_precision),
        margin_init=Decimal("0.125"),
        margin_maint=Decimal("0.05"),
        maker_fee=Decimal("0"),
        taker_fee=Decimal("0"),
        ts_event=0,
        ts_init=0,
    )


def build_vanilla_engine(symbol: str, prec: int) -> BacktestEngine:
    engine = BacktestEngine(
        BacktestEngineConfig(logging=LoggingConfig(log_level="WARNING", bypass_logging=True))
    )
    engine.add_venue(
        venue=VENUE,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(2_000_000, USDT)],
        default_leverage=Decimal("1"),
    )
    engine.add_instrument(make_zero_fee_instrument(symbol, prec, 10 ** -prec, 0.001))
    return engine


def official_cfg(bar_type: BarType) -> EMACrossConfig:
    return EMACrossConfig(
        instrument_id=bar_type.instrument_id,
        bar_type=bar_type,
        trade_size=TRADE_SIZE,
        fast_ema_period=FAST,
        slow_ema_period=SLOW,
        subscribe_quote_ticks=False,
        subscribe_trade_ticks=False,
        request_bars=False,
        unsubscribe_data_on_stop=False,
        close_positions_on_stop=True,
    )


def _money(x) -> float:
    if x is None:
        return 0.0
    if isinstance(x, (list, tuple)):
        return sum(float(str(m).replace(" USDT", "")) for m in x)
    return float(str(x).replace(" USDT", ""))


def collect(engine: BacktestEngine) -> dict:
    fills = engine.trader.generate_order_fills_report().reset_index()
    pos = engine.trader.generate_positions_report()
    acct = engine.portfolio.account(VENUE)
    end_bal = float(str(acct.balance_total(USDT)).replace(" USDT", ""))
    f = pd.DataFrame({
        "ts_last": pd.to_datetime(fills["ts_last"], utc=True).astype("int64"),
        "side": fills["side"].astype(str),
        "qty": fills["filled_qty"].astype(float),
        "px": fills["avg_px"].astype(float),
        "liq": fills["liquidity_side"].astype(str),
        "comm": [_money(c) for c in fills["commissions"]],
        "reduce_only": fills["is_reduce_only"].astype(bool),
    })
    realized = sum(_money(v) for v in pos["realized_pnl"]) if len(pos) else 0.0
    return {
        "fills_df": f,
        "fills": int(len(f)),
        "positions": int(len(pos)),
        "realized_pnl": float(realized),
        "total_comm": float(f["comm"].sum()),
        "end_balance": end_bal,
        "pnl_net": end_bal - 2_000_000.0,  # 起始权益 2,000,000（USDT 精度 10^6，即 2000 U）
    }


def run_one(kind: str, bars: list, bar_type: BarType, symbol: str, prec: int,
            signals: dict[int, int]) -> dict:
    if kind == "vanilla":
        engine = build_vanilla_engine(symbol, prec)
    else:
        engine = build_engine(symbol, price_precision=prec, tick_size=10 ** -prec, lot_size=0.001)
    engine.add_data(bars)
    if kind == "precomp":
        strat = PrecomputedEmaCross(bar_type.instrument_id, bar_type, signals)
    else:
        strat = EMACross(official_cfg(bar_type))
    engine.add_strategy(strat)
    t0 = time.perf_counter()
    engine.run()
    secs = time.perf_counter() - t0
    out = collect(engine)
    out["secs"] = round(secs, 2)
    engine.dispose()
    return out


def diff_fills(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    n = min(len(a), len(b))
    same_len = len(a) == len(b)
    cols = ["ts_last", "side", "qty", "px", "liq", "reduce_only"]
    eq = {c: bool((a[c].iloc[:n].values == b[c].iloc[:n].values).all()) for c in cols}
    match = int(sum(1 for i in range(n)
                    if all(a[c].iat[i] == b[c].iat[i] for c in cols)))
    first_diff = None
    if match != n or not same_len:
        for i in range(n):
            if not all(a[c].iat[i] == b[c].iat[i] for c in cols):
                first_diff = {
                    "index": i,
                    "A": {c: (int(a[c].iat[i]) if c == "ts_last" else str(a[c].iat[i])) for c in cols},
                    "B": {c: (int(b[c].iat[i]) if c == "ts_last" else str(b[c].iat[i])) for c in cols},
                }
                break
    return {"same_len": same_len, "len_A": len(a), "len_B": len(b),
            "exact_match": match, "all_cols_equal": eq, "first_diff": first_diff}


def main() -> None:
    symbol = sys.argv[1] if len(sys.argv) > 1 else "BTCUSDT"
    month = sys.argv[2] if len(sys.argv) > 2 else "2026-11"

    prec = infer_price_precision(symbol, month, ZIP_ROOT)
    bar_type = BarType.from_str(f"{symbol}-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")
    df = load_1m_frame(symbol, month, zip_root=ZIP_ROOT)
    bars = frame_to_bars(df, bar_type, price_precision=prec, size_precision=3)
    signals = build_signals(df, bars)
    print(f"[数据] {symbol} {month} bars={len(bars)} prec={prec} 信号bar={len(signals)}")

    runs: dict[str, dict] = {}
    for kind in ("official", "precomp", "vanilla"):
        r = run_one(kind, bars, bar_type, symbol, prec, signals)
        runs[kind] = r
        print(f"[{kind:8s}] fills={r['fills']:5d} positions={r['positions']:5d} "
              f"comm={r['total_comm']:.4f} pnl_net={r['pnl_net']:+.4f} "
              f"realized={r['realized_pnl']:+.4f} end={r['end_balance']:.4f} secs={r['secs']}")

    cmp_official_precomp = diff_fills(runs["official"]["fills_df"], runs["precomp"]["fills_df"])
    cmp_official_vanilla = diff_fills(runs["official"]["fills_df"], runs["vanilla"]["fills_df"])

    summary = {
        "symbol": symbol, "month": month, "bars": len(bars),
        "fast": FAST, "slow": SLOW, "trade_size": str(TRADE_SIZE),
        "runs": {k: {kk: vv for kk, vv in v.items() if kk != "fills_df"} for k, v in runs.items()},
        "cmp_official_vs_precomp": cmp_official_precomp,
        "cmp_official_vs_vanilla": cmp_official_vanilla,
        "fee_check": {
            "official_minus_vanilla_pnl": runs["official"]["pnl_net"] - runs["vanilla"]["pnl_net"],
            "official_total_comm": runs["official"]["total_comm"],
        },
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"official_cmp_{symbol}_{month}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print("\n=== 对拍结果 ===")
    print("A official vs B precomp :", "PASS 全部一致" if (
        cmp_official_precomp["same_len"] and not cmp_official_precomp["first_diff"]
        and all(cmp_official_precomp["all_cols_equal"].values())) else "DIFF 见下")
    print("A official vs C vanilla :", "PASS 全部一致" if (
        cmp_official_vanilla["same_len"] and not cmp_official_vanilla["first_diff"]
        and all(cmp_official_vanilla["all_cols_equal"].values())) else "DIFF 见下")
    print("手续费核对: official_pnl - vanilla_pnl = "
          f"{summary['fee_check']['official_minus_vanilla_pnl']:.5f}  vs total_comm="
          f"{summary['fee_check']['official_total_comm']:.5f}  "
          f"差={abs(summary['fee_check']['official_minus_vanilla_pnl'] + summary['fee_check']['official_total_comm']):.6f}")
    print("[落盘]", out)


if __name__ == "__main__":
    main()