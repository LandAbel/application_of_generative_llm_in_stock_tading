from collections import defaultdict

import pytest

from stocklab import evaluator
from stocklab.evaluator import MissingOpen, evaluate
from stocklab.models import EventResult, Policy


def test_fees_and_fills_are_scored_after_decisions(market, approved, settings, monkeypatch):
    logs = defaultdict(list)
    opening_price = evaluator.opening_price
    rebalances = market.rebalances("test")
    execution_dates = [rebalance.execution.day for rebalance in rebalances]

    def checked_open(prices, session):
        if session.day in execution_dates:
            assert len(logs["decisions"]) == (execution_dates.index(session.day) + 1) * 2
        return opening_price(prices, session)

    monkeypatch.setattr(evaluator, "opening_price", checked_open)
    metrics = evaluate("score", settings, market, rebalances, lambda _: approved,
                       lambda name, row: logs[name].append(row))
    for policy in Policy:
        buy, sell = [fill for fill in logs["fills"] if fill["policy"] == policy.value]
        assert (buy["side"], sell["side"]) == ("BUY", "SELL")
        assert buy["session"] == "2023-11-06"
        assert sell["session"] == "2023-12-04"
        assert sell["reason"] == "final_liquidation"
        assert buy["fee"] == pytest.approx(buy["notional"] * 0.001)
        assert sell["fee"] == pytest.approx(sell["notional"] * 0.001)
        assert metrics["strategies"][policy.value]["fees_paid"] == pytest.approx(buy["fee"] + sell["fee"])
        expected = 1 / 1.001 * sell["price"] / buy["price"] * 0.999 - 1
        assert metrics["strategies"][policy.value]["compounded_net_return"] == pytest.approx(expected)
    assert metrics["net_return_difference"] == 0
    assert len(logs["outcomes"]) == 2 * len(rebalances)


def test_scoring_pauses_after_logging_decisions_for_a_missing_open(market, settings):
    logs = defaultdict(list)
    rebalances = market.rebalances("test")
    missing = rebalances[0].execution.day
    market.prices.rows[missing]["open"] = ""
    with pytest.raises(MissingOpen, match=str(missing)):
        evaluate("paused", settings, market, rebalances, lambda _: EventResult(),
                 lambda name, row: logs[name].append(row))
    assert len(logs["decisions"]) == 2
    assert not logs["fills"]
    assert not logs["outcomes"]


def test_altering_a_later_open_keeps_earlier_decisions_identical(market, approved, settings):
    rebalances = market.rebalances("test")

    def run():
        records = []
        evaluate("leakage-check", settings, market, rebalances, lambda _: approved,
                 lambda name, row: records.append(row) if name == "decisions" else None)
        return records

    original = run()
    market.prices.rows[rebalances[-1].execution.day]["open"] = "500"
    altered = run()
    assert len(original) == len(altered) == 8
    assert original == altered
