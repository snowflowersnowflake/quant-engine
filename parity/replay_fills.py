"""线上对拍（第一阶段：撮合与记账语义）。

做法：
- 取东京机真实逐笔成交 fills.csv（q6 + q6t），选一个有成交的交易日；
- 在 Nautilus 引擎里回放当日 1m K 线，把每一笔真实成交**按原方向、原数量、原时刻**重新下单；
- 引擎撮合的成交与真实成交逐笔比对：价格差（bps）、手续费差、成交时刻差。

判定口径（保守、无前视）：
- 真实成交发生在第 m 分钟，就在第 m 根 bar 收盘后立刻下单，引擎只能在 m+1 根 bar 开盘成交；
- 因此"引擎成交价 vs 真实成交价"的差额，就是这 1 分钟内价格继续走的距离，属真实执行摩擦，不是引擎 bug；
- 若真实成交价落在其所属 bar 的 [low, high] 内、且引擎成交价与真实价的差额中位数远小于 bar 振幅，说明数据对齐与撮合语义正常；
- 手续费按 taker 0.045% 复算，与交易所实际 commission 逐笔比对，偏差应接近 0。
"""

from __future__ import annotations

import math
import sys
import zipfile
from decimal import Decimal
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide, TimeInForce
from nautilus_trader.model.identifiers import ClientOrderId
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.strategy import Strategy

from core.engine import VENUE, build_engine
from data.kline_loader import COLUMNS, frame_to_bars

KCOL = ["open_time", "open", "high", "low", "close", "volume", "close_time"]
DATA = Path(__file__).resolve().parent / "data"


def price_precision(prices: pd.Series) -> int:
    """按当日真实成交价的小数位数推断价格精度（上限 8）。"""
    s = prices.astype(str)
    dec = s.str.split(".").str[1].fillna("").str.rstrip("0").str.len()
    return int(max(2, min(8, dec.max())))


def load_day_bars(symbol: str, day: str, precision: int):
    path = DATA / f"{symbol}-1m-{day}.zip"
    with zipfile.ZipFile(path) as zf:
        with zf.open(zf.namelist()[0]) as fh:
            head = fh.readline(200).decode(errors="replace").strip()
        has_header = head.startswith("open_time")
        with zf.open(zf.namelist()[0]) as fh:
            df = pd.read_csv(fh, header=0 if has_header else None, names=COLUMNS)
    df = df.drop_duplicates("open_time").sort_values("open_time").reset_index(drop=True)
    bar_type = BarType.from_str(f"{symbol}-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")
    bars = frame_to_bars(df, bar_type, price_precision=precision, size_precision=3)
    return df, bars, bar_type


class FillReplay(Strategy):
    """把真实成交原样重放：第 m 根 bar 收盘后，为落在第 m 分钟内的成交下单。"""

    def __init__(self, bar_type: BarType, bar_close_ms: list[int], fills_by_minute: dict[int, list[dict]]):
        super().__init__()
        self.bar_type = bar_type
        self.bar_close_ms = bar_close_ms        # 每根 bar 的 close_time(ms)，升序
        self.fills_by_minute = fills_by_minute  # minute_index -> 待重放成交
        self.idx = 0
        self.expected: dict[str, dict] = {}
        self.matched: list[dict] = []

    def on_start(self) -> None:
        self.subscribe_bars(self.bar_type)

    def on_bar(self, bar) -> None:
        m = self.idx
        self.idx += 1
        for k, f in enumerate(self.fills_by_minute.get(m, [])):
            cid = f"R{m}-{k}"
            self.expected[cid] = f
            self.submit_order(
                self.order_factory.market(
                    instrument_id=self.bar_type.instrument_id,
                    order_side=OrderSide.BUY if f["side"] == "BUY" else OrderSide.SELL,
                    quantity=Quantity(f["qty"], 3),
                    time_in_force=TimeInForce.IOC,
                    client_order_id=ClientOrderId(cid),
                )
            )

    def on_order_filled(self, event) -> None:
        cid = str(event.client_order_id)
        real = self.expected.get(cid)
        if real is None:
            return
        self.matched.append(
            {
                "key": cid,
                "side": real["side"],
                "real_price": real["price"],
                "real_qty": real["qty"],
                "real_commission": real["commission"],
                "real_pnl": real["pnl"],
                "real_ts": real["ts_ns"],
                "real_maker": real["maker"],
                "eng_price": float(event.last_px),
                "eng_qty": float(event.last_qty),
                "eng_commission": float(event.commission),
                "eng_ts": int(event.ts_event),
            }
        )


def run_symbol(symbol: str, day: str, day_slice: pd.DataFrame) -> tuple[list[dict], dict]:
    precision = price_precision(day_slice["price"])
    df, bars, bar_type = load_day_bars(symbol, day, precision)
    close_ms = df["close_time"].astype("int64").tolist()

    # 真实成交按"所属分钟"分桶（bar 的 close_time 覆盖 [close-59s, close] 这一分钟）
    minute_of = {}
    for i, ct in enumerate(close_ms):
        minute_of[ct - 59_999] = i  # 该分钟起点
    fills_by_minute: dict[int, list[dict]] = {}
    for row in day_slice.itertuples(index=False):
        ts_ms = int(row.utc.value // 10**6)  # tz-aware UTC -> ms
        idx = minute_of.get(ts_ms - ts_ms % 60_000)  # 找落在哪一分钟
        if idx is None:
            continue
        fills_by_minute.setdefault(idx, []).append(
            {
                "side": row.side,
                "price": float(row.price),
                "qty": float(row.qty),
                "commission": float(row.commission),
                "maker": int(row.maker),
                "pnl": float(row.pnl),
                "ts_ns": ts_ms * 10**6,
            }
        )

    engine = build_engine(symbol, price_precision=precision,
                          tick_size=10 ** (-precision), lot_size=0.001)
    engine.add_data(bars)
    strat = FillReplay(bar_type, close_ms, fills_by_minute)
    engine.add_strategy(strat)
    engine.run()
    return strat.matched, {"bars": len(bars), "precision": precision,
                           "symbol": symbol, "day": day, "df": df}


def main() -> None:
    day = sys.argv[1] if len(sys.argv) > 1 else "2026-12-20"
    fills = pd.read_csv(DATA / "fills.csv", dtype={"sym": str})
    # ts_cst 是北京时间(CST, UTC+8)，K 线时间戳是 UTC，必须转换后再比对，否则整体错位 8 小时
    naive = pd.to_datetime(fills["ts_cst"])
    fills["utc"] = naive.dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC")
    # 按 UTC 日切分：K 线文件是 UTC 日，按 CST 日筛会漏掉 CST 00:00–07:59 那一截
    fills["day_utc"] = fills["utc"].dt.strftime("%Y-%m-%d")

    day_rows = fills[fills["day_utc"] == day].copy()
    print(f"[对拍日] {day}  真实成交 {len(day_rows)} 笔  {day_rows['sym'].nunique()} 个币")

    all_match: list[dict] = []
    for sym, part in day_rows.groupby("sym"):
        matched, meta = run_symbol(sym, day, part.reset_index(drop=True))
        df = meta["df"]
        for m in matched:
            real_ts_ms = m["real_ts"] // 10**6
            bar = df[df["close_time"] >= real_ts_ms].iloc[0]
            next_bar = df[df["close_time"] >= real_ts_ms].iloc[1] if len(df[df["close_time"] >= real_ts_ms]) > 1 else bar
            m["sym"] = sym
            m["in_bar_range"] = bool(bar["low"] <= m["real_price"] <= bar["high"])
            m["next_open"] = float(next_bar["open"])
            m["bar_range_bps"] = float((bar["high"] - bar["low"]) / m["real_price"] * 1e4)
            sign = 1 if m["side"] == "BUY" else -1
            m["price_delta_bps"] = (m["eng_price"] / m["real_price"] - 1) * 1e4 * sign
        all_match.extend(matched)
        print(f"  {sym:14s} bars={meta['bars']:5d} prec={meta['precision']} "
              f"重放={len(matched)}/{len(part)} 笔")

    if not all_match:
        print("无可比对成交")
        return

    r = pd.DataFrame(all_match)
    r.to_csv(DATA / f"parity_{day}.csv", index=False)

    print("\n==== 对拍汇总 ====")
    print(f"可比对成交：{len(r)} 笔")
    print(f"真实价落在所属 bar [low,high] 内：{r['in_bar_range'].mean()*100:.2f}%")
    print(f"数量一致：{(r['real_qty'].round(3) == r['eng_qty'].round(3)).mean()*100:.2f}%")
    d = r["price_delta_bps"]
    print(f"引擎成交价 vs 真实价（按方向取号，正=吃亏）")
    print(f"  中位数 {d.median():+.2f} bps  |  均值 {d.mean():+.2f}  |  |中位| {d.abs().median():.2f}")
    print(f"  p10 {d.quantile(.1):+.2f}  p90 {d.quantile(.9):+.2f}  |  最大 {d.abs().max():.2f}")
    print(f"  当前分钟 bar 振幅中位 {r['bar_range_bps'].median():.1f} bps  "
          f"（成交价偏差仅为振幅的 {d.abs().median()/r['bar_range_bps'].median()*100:.1f}%）")
    # 重放用市价单，必然吃 taker 费率；maker 腿的真实费用要等第二阶段（限价单重放）才对得上，
    # 所以费率口径只在 taker 子集上判定。
    # 费率口径比对：用"手续费/成交额"的隐含费率(bp)相比，避免真实费用接近 0 时相对差爆炸
    tk = r[r["real_maker"] == 0]
    tk_rate_gap = ((tk["eng_commission"] / (tk["eng_price"] * tk["eng_qty"])
                    - tk["real_commission"] / (tk["real_price"] * tk["real_qty"])) * 1e4)
    mk = r[r["real_maker"] == 1]
    print(f"手续费[taker 子集 {len(tk)} 笔]：隐含费率差 中位 {tk_rate_gap.abs().median():.3f} bp  "
          f"p90 {tk_rate_gap.abs().quantile(.9):.3f} bp  |  差<=1bp 占比 {(tk_rate_gap.abs() <= 1).mean()*100:.1f}%")
    if len(mk):
        mk_rate = (mk["real_commission"] / (mk["real_price"] * mk["real_qty"])).median() * 1e4
        print(f"手续费[maker 子集 {len(mk)} 笔]：真实隐含 {mk_rate:.2f} bp（市价重放记 5.0 bp，留第二阶段限价单重放）")
    lat = (r["eng_ts"] - r["real_ts"]) / 1e9
    print(f"成交时刻：引擎晚于真实 中位 {lat.median():.0f}s  p90 {lat.quantile(.9):.0f}s（1m 粒度下预期 0–60s）")

    print("\n==== 判定 ====")
    ok_range = r["in_bar_range"].mean() >= 0.99
    ok_qty = (r["real_qty"].round(3) == r["eng_qty"].round(3)).mean() >= 0.999
    ok_bias = abs(d.median()) <= 15
    ok_noise = d.abs().median() <= 0.35 * r["bar_range_bps"].median()
    ok_fee = tk_rate_gap.abs().median() <= 1.0
    for name, ok in [("数据对齐（真实价在所属 bar 区间内）", ok_range),
                     ("成交数量一致", ok_qty),
                     ("价格无系统性偏差(|中位|<=15bps)", ok_bias),
                     ("价差落在分钟噪声内(|中位|<=35%振幅)", ok_noise),
                     ("手续费口径可复算（taker 隐含费率差<=1bp）", ok_fee)]:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


if __name__ == "__main__":
    main()
