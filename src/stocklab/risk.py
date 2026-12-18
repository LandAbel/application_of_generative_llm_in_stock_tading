"""Apply the ordered price, evidence, and position rules."""

from typing import NamedTuple, Optional

from .models import Action, EventResult, Indicators, Policy, Snapshot, Stance, Uncertainty
from .settings import StrategySettings


class Ruling(NamedTuple):
    action: Action
    reason: str
    target_exposure: int


def decide(
    snapshot: Snapshot,
    indicators: Optional[Indicators],
    evidence: EventResult,
    exposure: int,
    policy: Policy,
    rules: StrategySettings,
) -> Ruling:
    if exposure not in (0, 1):
        raise ValueError("Exposure must be cash (0) or fully long (1)")
    if indicators is None:
        return Ruling(Action.NO_TRADE, snapshot.market_issue or "indicators_unavailable", exposure)
    if exposure and indicators.close <= indicators.sma:
        return Ruling(Action.SELL, "close_at_or_below_sma", 0)

    analysis = evidence.analysis
    if policy == Policy.FILTERED:
        if snapshot.filing is None or snapshot.filing_age_days is None:
            return Ruling(Action.NO_TRADE, "filing_missing", exposure)
        if snapshot.filing_age_days > rules.max_filing_age_days:
            return Ruling(Action.NO_TRADE, "filing_stale", exposure)
        if evidence.issue or analysis is None:
            return Ruling(Action.NO_TRADE, evidence.issue or "evidence_unverified", exposure)
        if analysis.uncertainty == Uncertainty.HIGH:
            return Ruling(Action.NO_TRADE, "evidence_uncertainty_high", exposure)

    if exposure:
        return Ruling(Action.HOLD, "long_position_retained", exposure)
    if indicators.close <= indicators.sma:
        return Ruling(Action.HOLD, "close_at_or_below_sma", exposure)
    if indicators.rsi >= rules.entry_rsi_cap:
        return Ruling(Action.HOLD, "rsi_at_or_above_cap", exposure)
    if policy == Policy.FILTERED and analysis is not None and analysis.stance != Stance.SUPPORTIVE:
        if rules.allow_mixed_earnings_entries and analysis.stance == Stance.MIXED:
            return Ruling(Action.BUY, "mixed_earnings_entry_allowed", 1)
        return Ruling(Action.HOLD, f"earnings_{analysis.stance.value}", exposure)
    return Ruling(Action.BUY, "entry_checks_passed", 1)
