from datetime import datetime, timezone

import pytest

from stocklab.validation import SnapshotBuilder


def test_nasdaq_session_clocks_follow_dst_and_holiday(market):
    first, after_dst, _, thanksgiving = market.rebalances("test")
    assert first.cutoff.isoformat() == "2023-11-03T22:00:00+00:00"
    assert first.execution.opens_at.isoformat() == "2023-11-06T14:30:00+00:00"
    assert after_dst.cutoff.isoformat() == "2023-11-10T23:00:00+00:00"
    assert thanksgiving.session.closes_at.isoformat() == "2023-11-24T18:00:00+00:00"
    assert thanksgiving.cutoff.isoformat() == "2023-11-24T23:00:00+00:00"


def test_eligibility_waits_until_next_session_close(snapshot):
    assert snapshot.filing_eligible_at.isoformat() == "2023-11-03T20:00:00+00:00"
    assert snapshot.filing_age_days == 1


def test_later_publication_cannot_enter_earlier_snapshot(market, snapshot, settings, filing):
    metadata = filing.metadata.model_copy(update={
        "accession": "0000320193-23-990105",
        "form": "8-K/A",
        "published_at": datetime(2023, 11, 6, 14, tzinfo=timezone.utc),
    })
    amendment = filing.model_copy(update={"metadata": metadata})
    changed = SnapshotBuilder(settings, market.prices, (filing, amendment))
    first, second, *_ = changed.rebalances("test")
    assert changed.build(first) == snapshot
    assert changed.build(second).filing.source_id == amendment.source_id


@pytest.mark.parametrize(("change", "issue"), [
    ("missing_close", "price_close_missing"),
    ("duplicate", "price_session_duplicate"),
    ("wrong_currency", "price_identity_mismatch"),
    ("dividend_adjusted", "price_basis_unverified"),
    ("zero", "price_bar_invalid"),
])
def test_invalid_current_bar(market, change, issue):
    rebalance = market.rebalances("test")[0]
    row = market.prices.rows[rebalance.session.day]
    if change == "duplicate":
        market.prices.rows[rebalance.session.day] = None
    if change == "missing_close":
        row["close"] = ""
    if change == "wrong_currency":
        row["currency"] = "EUR"
    if change == "dividend_adjusted":
        row["price_basis"] = "total_return"
    if change == "zero":
        row["close"] = "0"
    assert market.build(rebalance).market_issue == issue


def test_development_intervals_end_before_test(market, settings):
    assert market.rebalances("development")[-1].following_execution.day < settings.schedule.test_start
