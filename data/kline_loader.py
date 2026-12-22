"""1m K 线数据加载器。

数据源统一走 data 目录 / ql_zips 的币安 1m CSV（zip 包），输出 Nautilus 的 Bar 序列。
只做一件事：把 CSV 变成引擎认识的对象，不含任何策略逻辑。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity

# 币安 1m CSV 表头
COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count",
    "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]

DEFAULT_ZIP_ROOT = Path(r"C:\Users\29331\ql_zips")
DEFAULT_DATA_ROOT = Path(r"C:\Users\29331\Desktop\量化人机协同\data\一分钟K线_全币池近一年")


def resolve_zip(symbol: str, month: str, zip_root: Path | None = None) -> Path:
    """按 symbol + YYYY-MM 定位 zip，优先 ql_zips，其次 data 目录副本。"""
    roots = [zip_root] if zip_root else [DEFAULT_ZIP_ROOT, DEFAULT_DATA_ROOT]
    for root in roots:
        if root is None:
            continue
        p = root / f"{symbol}-1m-{month}.zip"
        if p.exists():
            return p
    raise FileNotFoundError(f"找不到 {symbol} {month} 的 1m zip")


def load_1m_frame(symbol: str, month: str, zip_root: Path | None = None) -> pd.DataFrame:
    """读一个月 1m 数据，返回按 open_time 升序、已去重的 DataFrame。"""
    path = resolve_zip(symbol, month, zip_root)
    with zipfile.ZipFile(path) as zf:
        name = zf.namelist()[0]
        with zf.open(name) as fh:
            df = pd.read_csv(fh, header=0, names=COLUMNS)
    df = df.drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)
    df["ts"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df


def frame_to_bars(df: pd.DataFrame, bar_type: BarType, price_precision: int = 2,
                  size_precision: int = 3) -> list[Bar]:
    """DataFrame -> Bar 列表。ts_event 用 bar 收盘时刻，避免"收盘前可见"的隐性前视。"""
    bars: list[Bar] = []
    for row in df.itertuples(index=False):
        ts_close = int(row.close_time) * 1_000_000  # ms -> ns
        bars.append(
            Bar(
                bar_type=bar_type,
                open=Price(float(row.open), price_precision),
                high=Price(float(row.high), price_precision),
                low=Price(float(row.low), price_precision),
                close=Price(float(row.close), price_precision),
                volume=Quantity(float(row.volume), size_precision),
                ts_event=ts_close,
                ts_init=ts_close,
            )
        )
    return bars
