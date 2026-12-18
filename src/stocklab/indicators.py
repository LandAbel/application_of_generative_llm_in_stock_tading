"""Calculate SMA and Wilder RSI from observed closes."""

from math import fsum
from typing import Optional

from .models import Indicators, Snapshot
from .settings import StrategySettings


def calculate(snapshot: Snapshot, rules: StrategySettings) -> Optional[Indicators]:
    closes = snapshot.closes
    if snapshot.market_issue or len(closes) < rules.minimum_closes:
        return None

    window = rules.sma_window
    period = rules.rsi_period
    latest = closes[-1]
    sma = latest + fsum((close - latest) / window for close in closes[-window:])
    changes = [current - previous for previous, current in zip(closes, closes[1:])]
    gain = fsum(max(change, 0) / period for change in changes[:period])
    loss = fsum(max(-change, 0) / period for change in changes[:period])
    smoothing = (period - 1) / period
    for change in changes[period:]:
        gain = gain * smoothing + max(change, 0) / period
        loss = loss * smoothing + max(-change, 0) / period

    if loss == 0:
        rsi = 50.0 if gain == 0 else 100.0
    else:
        rsi = 100 - 100 / (1 + gain / loss)
    return Indicators(close=latest, sma=sma, rsi=rsi)
