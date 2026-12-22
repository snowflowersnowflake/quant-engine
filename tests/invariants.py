"""不变量检查：前视偏差的硬防线。

这些断言必须在每次回测结束后自动跑，违例数必须为 0，否则结果一律作废。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class InvariantReport:
    checked: int = 0
    violations: list[str] = field(default_factory=list)

    def add(self, ok: bool, message: str) -> None:
        self.checked += 1
        if not ok:
            self.violations.append(message)

    def raise_if_failed(self) -> None:
        if self.violations:
            head = "\n  ".join(self.violations[:20])
            raise AssertionError(
                f"不变量违例 {len(self.violations)}/{self.checked} 条，结果作废：\n  {head}"
            )


def check_no_lookahead(rounds: list[dict]) -> InvariantReport:
    """rounds: 每条含 entry_ts / exit_ts / signal_ts（纳秒）。

    规则：
    1. 成交不得早于信号 bar 收盘（signal_ts <= entry_ts）；
    2. 出场不得早于入场（entry_ts < exit_ts）；
    3. 同一层的出场时刻不得早于该层建仓时刻。
    """
    rep = InvariantReport()
    for r in rounds:
        key = r.get("key", "?")
        if "signal_ts" in r:
            rep.add(r["signal_ts"] <= r["entry_ts"], f"{key} 成交早于信号：{r['signal_ts']} > {r['entry_ts']}")
        rep.add(r["entry_ts"] < r["exit_ts"], f"{key} 出场早于入场：{r['entry_ts']} >= {r['exit_ts']}")
        for i, layer in enumerate(r.get("layers", [])):
            rep.add(layer["entry_ts"] < layer["exit_ts"], f"{key} 层{i} 出场早于入场")
    return rep


def check_bar_visibility(bars_seen: dict[str, int], decisions: list[dict]) -> InvariantReport:
    """决策时刻看到的 bar 序号不得超前于决策时刻。

    decisions: 每条含 ts（纳秒）与 used_bar_ts（纳秒，最后一根参与计算的 bar 收盘时刻）。
    """
    rep = InvariantReport()
    for d in decisions:
        rep.add(d["used_bar_ts"] <= d["ts"], f"决策用了未来 bar：{d['used_bar_ts']} > {d['ts']}")
    return rep
