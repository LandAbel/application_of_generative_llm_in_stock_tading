"""Build decision-time snapshots using the Nasdaq trading calendar."""

import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import pandas_market_calendars as mcal

from .ingestion import PriceSeries, digest
from .models import Filing, Snapshot
from .settings import Settings


NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Session:
    day: date
    opens_at: datetime
    closes_at: datetime


@dataclass(frozen=True)
class Rebalance:
    session: Session
    cutoff: datetime
    execution: Session
    following_execution: Session


@dataclass(frozen=True)
class EligibleFiling:
    filing: Filing
    eligible_at: datetime


class SnapshotBuilder:
    def __init__(self, settings: Settings, prices: PriceSeries, filings: tuple[Filing, ...]):
        self.settings = settings
        self.prices = prices
        schedule_settings = settings.schedule
        self._filings = []
        end = schedule_settings.test_end + timedelta(days=21)
        filing_dates = [
            max(filing.metadata.filing_date, filing.metadata.accepted_at.astimezone(NY).date())
            for filing in filings
        ]
        start = min([schedule_settings.warmup_start, *filing_dates])
        calendar = mcal.get_calendar(settings.asset.calendar)
        schedule = calendar.schedule(start_date=start, end_date=end, tz="UTC")
        self.sessions = tuple(
            Session(index.date(), row.market_open.to_pydatetime(), row.market_close.to_pydatetime())
            for index, row in schedule.iterrows()
        )
        self._dates = tuple(session.day for session in self.sessions)
        for filing, anchor in zip(filings, filing_dates):
            next_index = bisect_right(self._dates, anchor)
            if next_index == len(self.sessions):
                continue
            available_at = self.sessions[next_index].closes_at
            if filing.metadata.published_at:
                available_at = max(available_at, filing.metadata.published_at)
            self._filings.append(EligibleFiling(filing, available_at.astimezone(timezone.utc)))

    def rebalances(self, phase: str) -> tuple[Rebalance, ...]:
        settings = self.settings.schedule
        if phase == "development":
            start, end = settings.development_start, settings.development_end
        elif phase == "test":
            start, end = settings.test_start, settings.test_end
        else:
            raise ValueError(f"Unknown evaluation phase: {phase}")

        week_ends = {}
        for index, session in enumerate(self.sessions):
            year, week, _ = session.day.isocalendar()
            week_ends[year, week] = index

        rebalances = []
        end_indexes = tuple(week_ends.values())
        for index, next_index in zip(end_indexes, end_indexes[1:]):
            session = self.sessions[index]
            if not start <= session.day <= end or next_index + 1 >= len(self.sessions):
                continue
            following_execution = self.sessions[next_index + 1]
            if phase == "development" and following_execution.day >= settings.test_start:
                continue
            cutoff = datetime.combine(session.day, settings.cutoff_et, NY).astimezone(timezone.utc)
            if cutoff < session.closes_at:
                raise ValueError(f"Configured cutoff precedes market close on {session.day}")
            rebalances.append(
                Rebalance(session, cutoff, self.sessions[index + 1], following_execution)
            )
        if not rebalances:
            raise ValueError(f"No complete weekly intervals for {phase}")
        return tuple(rebalances)

    def _latest_filing(self, cutoff: datetime) -> Optional[EligibleFiling]:
        return max(
            (entry for entry in self._filings if entry.eligible_at <= cutoff),
            key=lambda entry: (
                entry.filing.metadata.filing_date,
                entry.filing.metadata.accepted_at,
                entry.filing.metadata.accession,
            ),
            default=None,
        )

    def build(self, rebalance: Rebalance) -> Snapshot:
        day = rebalance.session.day
        first = bisect_right(self._dates, self.settings.schedule.warmup_start - timedelta(days=1))
        end = bisect_right(self._dates, day)
        bars = []
        issue = None
        for session in reversed(self.sessions[first:end]):
            bar, bar_issue = self.prices.completed_bar(session.day)
            if bar is None:
                if len(bars) < self.settings.strategy.minimum_closes:
                    issue = bar_issue if session.day == day else f"price_history_gap:{bar_issue}"
                break
            bars.append(bar)
        if issue is None and len(bars) < self.settings.strategy.minimum_closes:
            issue = "price_history_insufficient"
        bars.reverse()
        observed = json.dumps([(str(bar.session), bar.close) for bar in bars]).encode("utf-8")
        price_source_id = f"prices:{self.settings.asset.ticker}:{day}:{digest(observed)}"
        selected = self._latest_filing(rebalance.cutoff)
        filing = selected.filing if selected else None
        return Snapshot(
            ticker=self.settings.asset.ticker,
            session=day,
            cutoff=rebalance.cutoff,
            closes=tuple(bar.close for bar in bars),
            market_issue=issue,
            price_source_id=price_source_id,
            filing=filing,
            filing_eligible_at=selected.eligible_at if selected else None,
            filing_age_days=(day - filing.metadata.filing_date).days if filing else None,
        )
