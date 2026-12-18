import pytest

from stocklab.models import Action, EventResult, Indicators, Policy, Stance, Uncertainty
from stocklab.risk import decide
from stocklab.settings import load_settings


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


@pytest.mark.parametrize(("stance", "allow_mixed", "ruling"), [
    (Stance.MIXED, None, (Action.HOLD, "earnings_mixed", 0)),
    (Stance.MIXED, False, (Action.HOLD, "earnings_mixed", 0)),
    (Stance.MIXED, True, (Action.BUY, "mixed_earnings_entry_allowed", 1)),
    (Stance.ADVERSE, False, (Action.HOLD, "earnings_adverse", 0)),
    (Stance.ADVERSE, True, (Action.HOLD, "earnings_adverse", 0)),
])
def test_earnings_entry_options(snapshot, approved, config_path, stance, allow_mixed, ruling):
    setting = "" if allow_mixed is None else f"allow_mixed_earnings_entries = {str(allow_mixed).lower()}\n"
    config = config_path.read_text(encoding="utf-8").replace("allow_mixed_earnings_entries = false\n", setting)
    rules = load_settings(config_path, config.encode("utf-8")).strategy
    analysis = approved.analysis.model_copy(update={"stance": stance})
    result = decide(snapshot, GOOD_PRICES, EventResult(analysis=analysis), 0, Policy.FILTERED, rules)
    assert result == ruling


def test_price_rules_still_apply_to_mixed_entries(snapshot, approved, settings):
    rules = settings.strategy.model_copy(update={"allow_mixed_earnings_entries": True})
    evidence = EventResult(analysis=approved.analysis.model_copy(update={"stance": Stance.MIXED}))
    rsi_at_cap = Indicators(close=103, sma=100, rsi=70)
    close_at_sma = Indicators(close=100, sma=100, rsi=61)
    assert decide(snapshot, rsi_at_cap, evidence, 0, Policy.FILTERED, rules) == (
        Action.HOLD, "rsi_at_or_above_cap", 0
    )
    assert decide(snapshot, close_at_sma, evidence, 0, Policy.FILTERED, rules) == (
        Action.HOLD, "close_at_or_below_sma", 0
    )


@pytest.mark.parametrize("allow_mixed", [False, True])
def test_high_uncertainty_or_unverified_citation_prevents_entry(snapshot, approved, settings, allow_mixed):
    rules = settings.strategy.model_copy(update={"allow_mixed_earnings_entries": allow_mixed})
    uncertain = approved.analysis.model_copy(update={"uncertainty": Uncertainty.HIGH, "stance": Stance.MIXED})
    high = decide(snapshot, GOOD_PRICES, EventResult(analysis=uncertain), 0, Policy.FILTERED, rules)
    invalid = EventResult(issue="evidence_quote_mismatch")
    blocked = decide(snapshot, GOOD_PRICES, invalid, 0, Policy.FILTERED, rules)
    baseline = decide(snapshot, GOOD_PRICES, invalid, 0, Policy.BASELINE, rules)
    assert high == (Action.NO_TRADE, "evidence_uncertainty_high", 0)
    assert blocked == (Action.NO_TRADE, "evidence_quote_mismatch", 0)
    assert baseline.action == Action.BUY
