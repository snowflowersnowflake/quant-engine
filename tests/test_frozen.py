"""口径冻结守卫。

跑法：
    .venv\\Scripts\\python.exe tests\\test_frozen.py

做两件事：
1. 常量核对：core.engine / data.kline_loader 的口径常量必须与 tests/frozen_manifest.json 一致；
2. 文件哈希核对：冻结范围内文件的 sha256 必须与清单一致（防止口径被悄悄改掉）。

任何一项 FAIL 都说明「冻结口径被改动」——按 BASELINE.md 的变更流程走：
先写 CHANGELOG 新条目、重跑 smoke_backtest.py / parity/replay_fills.py / parity/official_cmp.py 全 PASS，
再同步更新 tests/frozen_manifest.json 与 BASELINE.md 版本号。
"""

from __future__ import annotations

import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MANIFEST = ROOT / "tests" / "frozen_manifest.json"


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


def check_constants(m: dict) -> list[str]:
    import core.engine as ce
    import data.kline_loader as kl

    errs: list[str] = []
    c = m["constants"]
    pairs = [
        ("FEE_TAKER", ce.FEE_TAKER, Decimal(c["core.engine.FEE_TAKER"])),
        ("FEE_MAKER", ce.FEE_MAKER, Decimal(c["core.engine.FEE_MAKER"])),
        ("START_BALANCE", ce.START_BALANCE, int(c["core.engine.START_BALANCE"])),
        ("VENUE", str(ce.VENUE), c["core.engine.VENUE"]),
        ("DEFAULT_ZIP_ROOT", str(kl.DEFAULT_ZIP_ROOT), c["data.kline_loader.DEFAULT_ZIP_ROOT"]),
        ("DEFAULT_DATA_ROOT", str(kl.DEFAULT_DATA_ROOT), c["data.kline_loader.DEFAULT_DATA_ROOT"]),
    ]
    for name, got, want in pairs:
        if got != want:
            errs.append(f"常量 {name} 被改：当前={got!r} 冻结={want!r}")

    # 引擎装配出来的 instrument / venue 参数
    from nautilus_trader.model.currencies import USDT
    eng = ce.build_engine("BTCUSDT")
    instr = eng.cache.instrument(ce.make_instrument("BTCUSDT").id)
    got = {
        "maker_fee": str(instr.maker_fee),
        "taker_fee": str(instr.taker_fee),
        "margin_init": str(instr.margin_init),
        "margin_maint": str(instr.margin_maint),
        "min_notional": str(instr.min_notional),
        "max_quantity": str(instr.max_quantity),
    }
    want = {
        "maker_fee": "0.0002",
        "taker_fee": "0.0005",
        "margin_init": "0.125",
        "margin_maint": "0.05",
        "min_notional": "5",
        "max_quantity": "1000000",
    }
    for k in want:
        if float(got[k].split()[0]) != float(want[k]):
            errs.append(f"instrument.{k} 被改：当前={got[k]!r} 冻结={want[k]!r}")

    # FillModel 默认值（滑点 0、限价触碰必成）
    from nautilus_trader.backtest.models import FillModel
    fm = FillModel()
    if float(fm.prob_slippage) != float(m["fill_model"]["prob_slippage"]):
        errs.append(f"FillModel.prob_slippage 被改：当前={fm.prob_slippage} 冻结={m['fill_model']['prob_slippage']}")
    if float(fm.prob_fill_on_limit) != float(m["fill_model"]["prob_fill_on_limit"]):
        errs.append(f"FillModel.prob_fill_on_limit 被改：当前={fm.prob_fill_on_limit} 冻结={m['fill_model']['prob_fill_on_limit']}")
    return errs


def check_hashes(m: dict) -> list[str]:
    errs: list[str] = []
    for rel, want in m["files_sha256"].items():
        p = ROOT / rel
        if not p.exists():
            errs.append(f"冻结文件丢失：{rel}")
            continue
        got = _sha256(p)
        if got != want:
            errs.append(f"冻结文件被改：{rel}\n    当前 sha256={got}\n    冻结 sha256={want}")
    return errs


def run() -> int:
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    print(f"[口径冻结] 基线 v{m['version']}（冻结日 {m['frozen_at']}）")
    errs = check_constants(m) + check_hashes(m)
    if errs:
        print(f"\nFAIL —— 冻结口径被改动 {len(errs)} 处：")
        for e in errs:
            print("  -", e)
        print("\n请按 BASELINE.md 的变更流程处理：CHANGELOG 新条目 + 重跑三项验证 + 更新清单。")
        return 1
    print(f"PASS —— 常量与 {len(m['files_sha256'])} 个冻结文件哈希全部一致，口径未被改动。")
    return 0


def test_frozen() -> None:
    """pytest 兼容入口（若装了 pytest 可自动收集）。"""
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    errs = check_constants(m) + check_hashes(m)
    assert not errs, "\n".join(errs)


if __name__ == "__main__":
    raise SystemExit(run())