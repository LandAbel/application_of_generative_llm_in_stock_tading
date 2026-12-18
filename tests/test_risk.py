import pytest

from stocklab.models import Action, EventResult, Indicators, Policy, Stance, Uncertainty
from stocklab.risk import decide


GOOD_PRICES = Indicators(close=103, sma=100, rsi=61)


@pytest.mark.parametrize(("age", "action", "reason"), [
    (105, Action.BUY, "entry_checks_passed"),
    (106, Action.NO_TRADE, "filing_stale"),
])
def test_filing_age_boundary(snapshot, approved, settings, age, action, reason):
    dated = snapshot.model_copy(update={"filing_age_days": age})
    result = decide(dated, GOOD_PRICES, approved, 0, Policy.FILTERED, settings.strategy)
    assert (result.action, result.reason) == (action, reason)


def test_exit_at_sma_equality_even_without_filing(snapshot, settings):
    missing = snapshot.model_copy(update={"filing": None, "filing_age_days": None})
    equality = Indicators(close=100, sma=100, rsi=70)
    result = decide(missing, equality, EventResult(), 1, Policy.FILTERED, settings.strategy)
    assert result == (Action.SELL, "close_at_or_below_sma", 0)


def test_price_error_precedes_exit(snapshot, settings):
    invalid = snapshot.model_copy(update={"market_issue": "price_close_missing"})
    result = decide(invalid, None, EventResult(), 1, Policy.FILTERED, settings.strategy)
    assert result == (Action.NO_TRADE, "price_close_missing", 1)


@pytest.mark.parametrize("policy", list(Policy))
def test_rsi_at_70_prevents_entry(snapshot, approved, settings, policy):
    values = Indicators(close=103, sma=100, rsi=70)
    result = decide(snapshot, values, approved, 0, policy, settings.strategy)
    assert result == (Action.HOLD, "rsi_at_or_above_cap", 0)


@pytest.mark.parametrize("stance", [Stance.MIXED, Stance.ADVERSE])
def test_other_stances_keep_cash(snapshot, approved, settings, stance):
    analysis = approved.analysis.model_copy(update={"stance": stance})
    result = decide(snapshot, GOOD_PRICES, EventResult(analysis=analysis), 0, Policy.FILTERED, settings.strategy)
    assert result == (Action.HOLD, f"earnings_{stance.value}", 0)


def test_high_uncertainty_or_unverified_citation_prevents_entry(snapshot, approved, settings):
    uncertain = approved.analysis.model_copy(update={"uncertainty": Uncertainty.HIGH})
    high = decide(snapshot, GOOD_PRICES, EventResult(analysis=uncertain), 0, Policy.FILTERED, settings.strategy)
    invalid = EventResult(issue="evidence_quote_mismatch")
    blocked = decide(snapshot, GOOD_PRICES, invalid, 0, Policy.FILTERED, settings.strategy)
    baseline = decide(snapshot, GOOD_PRICES, invalid, 0, Policy.BASELINE, settings.strategy)
    assert high == (Action.NO_TRADE, "evidence_uncertainty_high", 0)
    assert blocked == (Action.NO_TRADE, "evidence_quote_mismatch", 0)
    assert baseline.action == Action.BUY
