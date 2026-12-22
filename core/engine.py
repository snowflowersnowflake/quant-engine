"""回测引擎装配：把"撮合与事件"交给 Nautilus，策略逻辑自己写。

原则：
- 引擎只负责数据回放、订单撮合、账本记账，不替策略做任何决策；
- 手续费/滑点参数集中在 build_engine 里，口径只改一处；
- 任何口径变更都必须重跑 smoke_backtest.py 和 parity 对拍。
"""

from __future__ import annotations

from decimal import Decimal

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Currency, Money, Price, Quantity

VENUE = Venue("BINANCE")

# 六号回测口径常量（与线上基线对齐，改这里即可，不要散落在策略里）
# 费率取自东京机 fills.csv 逐笔反推的**实际**扣费（2026-12-17→12-22，6460 笔）：
#   taker 隐含 5.0 bp（90% 分位 0.000500）、maker 隐含 2.0 bp（90% 分位 0.000200）
# 旧脚本用的 4.5/3.5 bp 与账户实际档位不符，maker 侧会把成本高估 75%，故此处以实盘为准。
FEE_TAKER = Decimal("0.0005")
FEE_MAKER = Decimal("0.0002")
START_BALANCE = 2_000_000  # 单位 USDT，10^6 精度下等价于 2000 U


def make_instrument(symbol: str, price_precision: int = 2, size_precision: int = 3,
                    tick_size: float = 0.01, lot_size: float = 0.001) -> CryptoPerpetual:
    """构造 USDT 本位永续合约标的（仅用于撮合与记账，不含行情）。"""
    return CryptoPerpetual(
        instrument_id=InstrumentId(Symbol(f"{symbol}-PERP"), VENUE),
        raw_symbol=Symbol(symbol),
        base_currency=Currency.from_str(symbol.replace("USDT", "")),
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=price_precision,
        size_precision=size_precision,
        price_increment=Price(tick_size, price_precision),
        size_increment=Quantity(lot_size, size_precision),
        multiplier=Quantity(1, 0),
        lot_size=Quantity(lot_size, size_precision),
        max_quantity=Quantity(1_000_000, size_precision),
        min_quantity=Quantity(lot_size, size_precision),
        max_notional=None,
        min_notional=Money(5, USDT),
        max_price=Price(1_000_000, price_precision),
        min_price=Price(tick_size, price_precision),
        margin_init=Decimal("0.125"),
        margin_maint=Decimal("0.05"),
        maker_fee=FEE_MAKER,
        taker_fee=FEE_TAKER,
        ts_event=0,
        ts_init=0,
    )


def build_engine(symbol: str, **instrument_kwargs) -> BacktestEngine:
    """建一个只含单标的、单撮合账户的引擎。"""
    engine = BacktestEngine(
        BacktestEngineConfig(
            logging=LoggingConfig(log_level="WARNING", bypass_logging=True),
        )
    )
    engine.add_venue(
        venue=VENUE,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(START_BALANCE, USDT)],
        default_leverage=Decimal("8"),
    )
    engine.add_instrument(make_instrument(symbol, **instrument_kwargs))
    return engine
