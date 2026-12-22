"""全池多进程回测运行器（示范策略：strategy/simple_ma_cross.py）。

用法：
    .venv\\Scripts\\python.exe run_multi.py --months 2026-11 --workers 16
    .venv\\Scripts\\python.exe run_multi.py --months 2026-10,2026-11 --symbols BTCUSDT,ETHUSDT
    .venv\\Scripts\\python.exe run_multi.py --months 2026-11 --limit 50

为什么是「多进程」不是「多线程」：
- NautilusTrader 引擎内部有全局单例状态，官方明确一个进程只能跑一个引擎实例；
- Python 回调本身受 GIL 限制，多线程不会真正并行。
所以按币种分片、每个子进程独立建引擎跑一个币，16 核就 16 个进程并行。

数据源：默认用 开源回测框架\\data\\一分钟K线_全币池近一年（可用 --zip-root 改）。
并行分片：ProcessPoolExecutor(max_workers=workers)，池大小默认 = CPU 逻辑核数。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import pandas as pd

ZIP_ROOT = ROOT / "data" / "一分钟K线_全币池近一年"
RESULTS_DIR = ROOT / "results"
DEFAULT_MONTHS = ["2026-11"]


# --------------------------------------------------------------------------- #
# 数据发现
# --------------------------------------------------------------------------- #
def scan_symbols(zip_root: Path = ZIP_ROOT) -> dict[str, set[str]]:
    """扫描数据目录：symbol -> 有哪些月份。"""
    out: dict[str, set[str]] = {}
    for p in zip_root.glob("*-1m-*.zip"):
        stem = p.stem  # SYM-1m-YYYY-MM
        try:
            sym, rest = stem.split("-1m-")
        except ValueError:
            continue
        out.setdefault(sym, set()).add(rest)
    return out


def list_symbols(months: list[str], zip_root: Path = ZIP_ROOT) -> list[str]:
    """返回在给定月份上都有数据的币种。"""
    want = set(months)
    return sorted(s for s, ms in scan_symbols(zip_root).items() if want.issubset(ms))


def infer_price_precision(symbol: str, month: str, zip_root: Path) -> int:
    """按原始 CSV 里 close 的小数位数推断价格精度（2~8）。"""
    path = zip_root / f"{symbol}-1m-{month}.zip"
    with zipfile.ZipFile(path) as zf:
        with zf.open(zf.namelist()[0]) as fh:
            df = pd.read_csv(fh, nrows=500, dtype=str)
    col = "close" if "close" in df.columns else df.columns[4]
    dec = df[col].astype(str).str.split(".").str[1].fillna("").str.rstrip("0").str.len()
    return int(max(2, min(8, int(dec.max()) if len(dec) else 2)))


# --------------------------------------------------------------------------- #
# 单币回测（每个子进程里执行）
# --------------------------------------------------------------------------- #
def run_symbol(symbol: str, months: list[str], fast: int = 10, slow: int = 30,
               zip_root: str | None = None, with_rounds: bool = False) -> dict:
    """在独立进程里跑一个币的回测，返回汇总 dict（可 pickle）。

    with_rounds=True 时额外在 `_rounds` 里带逐回合明细（Notebook 画图用），
    多进程池调用时保持 False，避免大对象跨进程传输。
    """
    from nautilus_trader.model.data import BarType
    from nautilus_trader.model.currencies import USDT

    from core.engine import VENUE, build_engine
    from data.kline_loader import frame_to_bars, load_1m_frame
    from strategy.simple_ma_cross import SimpleMaCross
    from tests.invariants import check_no_lookahead

    zr = Path(zip_root) if zip_root else ZIP_ROOT
    base = {
        "symbol": symbol, "months": ",".join(months), "ok": False,
        "trades": 0, "pnl": 0.0, "win_rate": 0.0, "fees": 0.0,
        "bars": 0, "signals": 0, "violations": 0, "error": "", "secs": 0.0,
    }
    t0 = time.perf_counter()
    try:
        prec = infer_price_precision(symbol, months[0], zr)

        frames = [load_1m_frame(symbol, m, zip_root=zr) for m in months]
        df = pd.concat(frames, ignore_index=True)
        df = df.drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)

        bar_type = BarType.from_str(f"{symbol}-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")
        bars = frame_to_bars(df, bar_type, price_precision=prec, size_precision=3)

        # 最小名义 5 USDT 约束：按首根收盘价折算出约 20 USDT 名义的固定数量，避免小币被拒单
        first_close = float(df["close"].iloc[0])
        qty = round(20.0 / first_close, 3) if first_close > 0 else 0.001
        qty = float(min(max(qty, 0.001), 1_000_000.0))

        engine = build_engine(symbol, price_precision=prec, tick_size=10 ** (-prec), lot_size=0.001)
        engine.add_data(bars)
        strat = SimpleMaCross(bar_type, fast=fast, slow=slow, qty=qty)
        engine.add_strategy(strat)
        engine.run()

        rep = check_no_lookahead(strat.rounds)
        pnl = float(sum(r["pnl"] for r in strat.rounds))
        trades = len(strat.rounds)
        wins = sum(1 for r in strat.rounds if r["pnl"] > 0)
        acct = engine.portfolio.account(VENUE)
        eq_end = float(acct.balance_total(USDT).as_double())

        base.update(
            ok=True, trades=trades, pnl=round(pnl, 4),
            win_rate=round(wins / trades * 100, 2) if trades else 0.0,
            bars=len(bars), signals=int(strat.signals),
            violations=len(rep.violations), equity_end=round(eq_end, 4),
            qty=qty, precision=prec,
        )
    except Exception as e:  # 单币失败不拖垮整池
        base["error"] = f"{type(e).__name__}: {e}"
    base["secs"] = round(time.perf_counter() - t0, 2)
    if with_rounds and base.get("ok"):
        base["_rounds"] = strat.rounds
    return base


# --------------------------------------------------------------------------- #
# 全池编排：多进程
# --------------------------------------------------------------------------- #
def run_universe(symbols: list[str], months: list[str], workers: int | None = None,
                 fast: int = 10, slow: int = 30, zip_root: str | None = None,
                 progress: bool = True) -> pd.DataFrame:
    """多进程按币分片跑完整池子，返回每个币一行的结果表。"""
    workers = workers or (os.cpu_count() or 4)
    rows: list[dict] = []
    done = 0
    total = len(symbols)
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run_symbol, s, months, fast, slow, zip_root): s for s in symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                r = fut.result()
            except Exception as e:  # 子进程崩溃
                r = {"symbol": sym, "ok": False, "error": f"{type(e).__name__}: {e}"}
            rows.append(r)
            done += 1
            if progress and (done % 25 == 0 or done == total):
                ok = sum(1 for x in rows if x.get("ok"))
                print(f"  [{done}/{total}] ok={ok}  elapsed={time.perf_counter()-t0:.1f}s", flush=True)

    out = pd.DataFrame(rows).sort_values("symbol").reset_index(drop=True)
    return out


def summarize(df: pd.DataFrame) -> dict:
    ok = df[df["ok"] == True]  # noqa: E712
    return {
        "symbols": int(len(df)),
        "ok": int(len(ok)),
        "failed": int(len(df) - len(ok)),
        "bars": int(ok["bars"].sum()),
        "trades": int(ok["trades"].sum()),
        "pnl": round(float(ok["pnl"].sum()), 2),
        "win_rate": round(float(ok["win_rate"].mean()), 2) if len(ok) else 0.0,
        "violations": int(ok["violations"].sum()),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="全池多进程回测（示范策略 SimpleMaCross）")
    ap.add_argument("--months", default=",".join(DEFAULT_MONTHS), help="逗号分隔，如 2026-10,2026-11")
    ap.add_argument("--symbols", default="all", help="all 或逗号分隔的币种列表")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个币（0=全池）")
    ap.add_argument("--workers", type=int, default=0, help="并行进程数（默认=CPU 核数）")
    ap.add_argument("--fast", type=int, default=10)
    ap.add_argument("--slow", type=int, default=30)
    ap.add_argument("--zip-root", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    months = [m.strip() for m in args.months.split(",") if m.strip()]
    zr = Path(args.zip_root) if args.zip_root else ZIP_ROOT

    if args.symbols == "all":
        symbols = list_symbols(months, zr)
    else:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.limit > 0:
        symbols = symbols[:args.limit]

    workers = args.workers or (os.cpu_count() or 4)
    print(f"[配置] months={months} symbols={len(symbols)} workers={workers} fast={args.fast} slow={args.slow}")
    t0 = time.perf_counter()
    df = run_universe(symbols, months, workers=workers, fast=args.fast, slow=args.slow,
                      zip_root=str(zr))
    dt = time.perf_counter() - t0

    RESULTS_DIR.mkdir(exist_ok=True)
    tag = months[0] if len(months) == 1 else f"{months[0]}_{months[-1]}"
    out = Path(args.out) if args.out else RESULTS_DIR / f"ma_cross_{tag}.csv"
    df.to_csv(out, index=False, encoding="utf-8-sig")

    s = summarize(df)
    print(f"\n[汇总] 币数 {s['symbols']} 成功 {s['ok']} 失败 {s['failed']} | bars={s['bars']:,} "
          f"| 回合 {s['trades']} | 总PnL {s['pnl']:+.2f} U | 平均胜率 {s['win_rate']}% "
          f"| 不变量违例 {s['violations']} | 用时 {dt:.1f}s ({dt/60:.1f} min)")
    if s["failed"]:
        bad = df[df["ok"] == False].head(8)  # noqa: E712
        for r in bad.itertuples():
            print(f"  [失败] {r.symbol}: {r.error}")
    print(f"[落盘] {out}")


if __name__ == "__main__":
    main()