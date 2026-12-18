import pytest

from stocklab.indicators import calculate


@pytest.mark.parametrize(("closes", "sma", "rsi"), [
    (tuple(range(1, 21)), 10.5, 100),
    (tuple(range(20, 0, -1)), 10.5, 0),
    ((100.1,) * 20, 100.1, 50),
])
def test_known_series(snapshot, settings, closes, sma, rsi):
    values = calculate(snapshot.model_copy(update={"closes": closes}), settings.strategy)
    assert values.sma == sma
    assert values.rsi == rsi


def test_wilder_updates_the_seed_with_each_new_change(snapshot, settings):
    closes = (*range(1, 15), 13, 14)
    rules = settings.strategy.model_copy(update={"sma_window": 2})
    values = calculate(snapshot.model_copy(update={"closes": closes}), rules)
    assert values.sma == 13.5
    assert values.rsi == pytest.approx((183 / 196) * 100)


def test_rejects_insufficient_or_invalid_history(snapshot, settings):
    short = snapshot.model_copy(update={"closes": snapshot.closes[-19:]})
    invalid = snapshot.model_copy(update={"market_issue": "price_close_missing"})
    assert calculate(short, settings.strategy) is None
    assert calculate(invalid, settings.strategy) is None
