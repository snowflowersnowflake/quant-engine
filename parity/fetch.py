"""对拍数据准备：拉东京机真实成交 fills.csv + 下载对应日 1m K 线。

只读：SSH 只做 SFTP 拉取，不执行任何写操作；K 线走 binance data.binance.vision 公开日包。
"""

from __future__ import annotations

import io
import sys
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

OUT = Path(__file__).resolve().parent / "data"
OUT.mkdir(parents=True, exist_ok=True)

SSH = dict(hostname="202.182.100.238", port=22, username="root",
           password="Fa.7BJ}G,3L%YD-9", timeout=20)


def pull_fills() -> Path:
    dst = OUT / "fills.csv"
    if dst.exists() and dst.stat().st_size > 10_000:
        print(f"[fills] 已存在 {dst} ({dst.stat().st_size} B)")
        return dst
    import paramiko

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(**SSH, allow_agent=False, look_for_keys=False)
    sftp = cli.open_sftp()
    sftp.get("/opt/qinglong6/data/slip/fills.csv", str(dst))
    sftp.close()
    cli.close()
    print(f"[fills] 拉取完成 {dst} ({dst.stat().st_size} B)")
    return dst


def download_daily_klines(symbol: str, day: str) -> Path:
    dst = OUT / f"{symbol}-1m-{day}.zip"
    if dst.exists() and dst.stat().st_size > 1000:
        return dst
    url = (f"https://data.binance.vision/data/futures/um/daily/klines/"
           f"{symbol}/1m/{symbol}-1m-{day}.zip")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    dst.write_bytes(data)
    return dst


def main() -> None:
    day = sys.argv[1] if len(sys.argv) > 1 else "2026-12-21"
    fills = pd.read_csv(pull_fills(), dtype={"sym": str})
    fills["ts"] = pd.to_datetime(fills["ts_cst"])
    today = fills[fills["ts"].dt.strftime("%Y-%m-%d") == day]
    syms = sorted(today["sym"].unique())
    print(f"[{day}] 成交 {len(today)} 笔，{len(syms)} 个币：{', '.join(syms)}")
    for s in syms:
        p = download_daily_klines(s, day)
        n = zipfile.ZipFile(p).namelist()
        print(f"  {s}: {p.stat().st_size} B  {n[0]}")


if __name__ == "__main__":
    main()
