"""全池多进程回测运行器（示范策略：strategy/simple_ma_cross.py）。

用法：
    .venv\\Scripts\\python.exe run_multi.py --months 2026-11 --workers 16
    .venv\\Scripts\\python.exe run_multi.py --start 2026-08-01 --end 2026-11-30 --workers 16
    .venv\\Scripts\\python.exe run_multi.py --start 2026-10-15 --end 2026-11-15 --limit 50
    .venv\\Scripts\\python.exe run_multi.py --months 2026-10,2026-11 --symbols BTCUSDT,ETHUSDT

日期区间：--start / --end（别名 --data-start / --data-end）支持
  - YYYY-MM-DD（按天，含端点，自动跨月读取并裁剪）
  - YYYY-MM（按月）
  给定 --start/--end 时优先于 --months。只给一端时另一端取数据目录的首/末月。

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


def _parse_bound(s: str, is_end: bool) -> pd.Timestamp:
    """把 'YYYY-MM-DD' 或 'YYYY-MM' 解析成 UTC 时间戳。

    is_end=True 时：'YYYY-MM' -> 该月最后一毫秒；'YYYY-MM-DD' -> 当日 23:59:59.999999999。
    """
    s = str(s).strip()
    if len(s) == 7:  # YYYY-MM
        p = pd.Period(s, freq="M")
        return p.end_time.tz_localize("UTC") if is_end else p.start_time.tz_localize("UTC")
    ts = pd.Timestamp(s).normalize()
    if is_end:
        return (ts + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)).tz_localize("UTC")
    return ts.tz_localize("UTC")


def months_between(start: str | None, end: str | None,
                   zip_root: Path = ZIP_ROOT) -> tuple[list[str], str | None, str | None]:
    """把日期区间换算成需要读取的月份列表与裁剪边界。

    返回 (months, start_ts, end_ts)：
    - months：覆盖区间的所有 YYYY-MM（含未在数据目录出现的月份，由 list_symbols 过滤）；
    - start_ts / end_ts：UTC 的 ISO 字符串，闭区间端点（用于裁剪跨月/半月数据）；都为 None 表示不裁剪。
    """
    avail = sorted({m for ms in scan_symbols(zip_root).values() for m in ms})
    if not avail:
        raise RuntimeError(f"数据目录没有找到 zip: {zip_root}")
    if start is None and end is None:
        return [], None, None
    if start is None:
        start = avail[0] + "-01"
    if end is None:
        end = avail[-1]
    st = _parse_bound(start, is_end=False)
    en = _parse_bound(end, is_end=True)
    if st > en:
        raise ValueError(f"--start {start} 晚于 --end {end}")
    months = []
    p = st.tz_convert(None).to_period("M")
    p_end = en.tz_convert(None).to_period("M")
    while p <= p_end:
        months.append(p.strftime("%Y-%m"))
        p += 1
    return months, st.isoformat(), en.isoformat()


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
               zip_root: str | None = None, with_rounds: bool = False,
               start_ts: str | None = None, end_ts: str | None = None) -> dict:
    """在独立进程里跑一个币的回测，返回汇总 dict（可 pickle）。

    start_ts / end_ts：UTC ISO 字符串的闭区间边界（来自 months_between），用于裁剪到任意日期区间；
    为 None 则整月全用。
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
        "range": f"{start_ts or ''}~{end_ts or ''}",
        "trades": 0, "pnl": 0.0, "win_rate": 0.0, "fees": 0.0,
        "bars": 0, "signals": 0, "violations": 0, "error": "", "secs": 0.0,
    }
    t0 = time.perf_counter()
    try:
        prec = infer_price_precision(symbol, months[0], zr)

        frames = [load_1m_frame(symbol, m, zip_root=zr) for m in months]
        df = pd.concat(frames, ignore_index=True)
        df = df.drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)

        # 任意日期区间裁剪（闭区间：start <= t <= end）
        if start_ts is not None:
            df = df[df["ts"] >= pd.Timestamp(start_ts)]
        if end_ts is not None:
            df = df[df["ts"] <= pd.Timestamp(end_ts)]
        df = df.reset_index(drop=True)
        if df.empty:
            raise ValueError(f"区间 {start_ts} ~ {end_ts} 内无 K 线")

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
                 progress: bool = True,
                 start_ts: str | None = None, end_ts: str | None = None) -> pd.DataFrame:
    """多进程按币分片跑完整池子，返回每个币一行的结果表。"""
    workers = workers or (os.cpu_count() or 4)
    rows: list[dict] = []
    done = 0
    total = len(symbols)
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(run_symbol, s, months, fast, slow, zip_root, False, start_ts, end_ts): s
                for s in symbols}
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
    ap.add_argument("--months", default=None, help="逗号分隔，如 2026-10,2026-11（不指定 --start/--end 时生效）")
    ap.add_argument("--start", "--data-start", dest="start", default=None,
                    help="起始日期：YYYY-MM-DD 或 YYYY-MM（含）")
    ap.add_argument("--end", "--data-end", dest="end", default=None,
                    help="结束日期：YYYY-MM-DD 或 YYYY-MM（含）")
    ap.add_argument("--symbols", default="all", help="all 或逗号分隔的币种列表")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 个币（0=全池）")
    ap.add_argument("--workers", type=int, default=0, help="并行进程数（默认=CPU 核数）")
    ap.add_argument("--fast", type=int, default=10)
    ap.add_argument("--slow", type=int, default=30)
    ap.add_argument("--zip-root", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    zr = Path(args.zip_root) if args.zip_root else ZIP_ROOT

    # 日期区间优先于 --months
    range_label = ""
    if args.start or args.end:
        months, start_ts, end_ts = months_between(args.start, args.end, zr)
        range_label = f"{args.start or '首'}~{args.end or '末'}"
    else:
        months = [m.strip() for m in (args.months or ",".join(DEFAULT_MONTHS)).split(",") if m.strip()]
        start_ts = end_ts = None

    if args.symbols == "all":
        symbols = list_symbols(months, zr)
    else:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if args.limit > 0:
        symbols = symbols[:args.limit]

    workers = args.workers or (os.cpu_count() or 4)
    print(f"[配置] range={range_label or '整月'} months={months} symbols={len(symbols)} "
          f"workers={workers} fast={args.fast} slow={args.slow}")
    t0 = time.perf_counter()
    df = run_universe(symbols, months, workers=workers, fast=args.fast, slow=args.slow,
                      zip_root=str(zr), start_ts=start_ts, end_ts=end_ts)
    dt = time.perf_counter() - t0

    RESULTS_DIR.mkdir(exist_ok=True)
    if range_label:
        tag = (args.start or "first").replace("-", "") + "_" + (args.end or "last").replace("-", "")
    elif len(months) == 1:
        tag = months[0]
    else:
        tag = f"{months[0]}_{months[-1]}"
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