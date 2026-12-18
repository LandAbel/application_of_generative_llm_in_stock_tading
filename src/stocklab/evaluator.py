"""Score the two policies at regular opening prices after decisions are saved."""

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Optional

from .decisions import synthesize
from .ingestion import PriceSeries
from .models import Action, Decision, EventResult, Policy, Snapshot
from .risk import decide
from .settings import Settings
from .validation import Rebalance, Session, SnapshotBuilder


class MissingOpen(ValueError):
    """An opening price must be verified before scoring can continue."""


def opening_price(prices: PriceSeries, session: Session) -> float:
    row, issue = prices.row_for(session.day)
    if row is None:
        raise MissingOpen(f"Scoring paused for {session.day}: {issue}")
    try:
        price = float(row["open"])
    except (TypeError, ValueError):
        price = float("nan")
    if not math.isfinite(price) or price <= 0:
        raise MissingOpen(f"Scoring paused for {session.day}: opening price missing or invalid")
    return price


@dataclass
class Portfolio:
    cash: float
    peak: float
    shares: float = 0.0
    max_drawdown: float = 0.0
    turnover: float = 0.0
    fees_paid: float = 0.0
    trades: int = 0
    blocked_entries: int = 0
    abstentions: Counter = field(default_factory=Counter)
    previous: Optional[Decision] = None
    interval_start_equity: Optional[float] = None

    @property
    def exposure(self) -> int:
        return int(self.shares > 0)

    def equity(self, price: float) -> float:
        return self.cash + self.shares * price

    def mark(self, price: float) -> float:
        equity = self.equity(price)
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError("Portfolio equity must be positive and finite")
        self.peak = max(equity, self.peak)
        self.max_drawdown = max(self.max_drawdown, 1 - equity / self.peak)
        return equity

    def trade(
        self,
        decision: Decision,
        session: Session,
        price: float,
        fee_rate: float,
        *,
        liquidation: bool = False,
    ) -> Optional[dict]:
        target = 0 if liquidation else decision.target_exposure
        if self.exposure == target:
            return None
        before = self.equity(price)
        if target == 1:
            notional = self.cash / (1 + fee_rate)
            self.shares = notional / price
            quantity = self.shares
            self.cash = 0.0
        else:
            quantity = self.shares
            notional = quantity * price
            self.shares = 0.0
            self.cash += notional * (1 - fee_rate)
        fee = notional * fee_rate
        self.fees_paid += fee
        self.trades += 1
        self.turnover += notional / before
        return {
            "decision_id": decision.decision_id,
            "policy": decision.policy.value,
            "session": session.day.isoformat(),
            "filled_at": session.opens_at.isoformat(),
            "side": "BUY" if target else "SELL",
            "reason": "final_liquidation" if liquidation else "weekly_decision",
            "price": price,
            "quantity": quantity,
            "notional": notional,
            "fee": fee,
            "cash_after": self.cash,
            "shares_after": self.shares,
        }

    def outcome(self, session: Session, ending_equity: float) -> Optional[dict]:
        if self.previous is None or self.interval_start_equity is None:
            return None
        return {
            "decision_id": self.previous.decision_id,
            "policy": self.previous.policy.value,
            "through_session": session.day.isoformat(),
            "through_open": session.opens_at.isoformat(),
            "starting_equity": self.interval_start_equity,
            "ending_equity": ending_equity,
            "net_return": ending_equity / self.interval_start_equity - 1,
        }

    def metrics(self, initial_cash: float) -> dict:
        return {
            "ending_equity": self.cash,
            "compounded_net_return": self.cash / initial_cash - 1,
            "maximum_drawdown": self.max_drawdown,
            "turnover": self.turnover,
            "trade_count": self.trades,
            "fees_paid": self.fees_paid,
            "blocked_entries": self.blocked_entries,
            "no_trade_reasons": dict(self.abstentions),
        }


def evaluate(
    run_id: str,
    settings: Settings,
    snapshots: SnapshotBuilder,
    rebalances: tuple[Rebalance, ...],
    lookup: Optional[Callable[[Snapshot], EventResult]],
    append: Callable[[str, object], None],
) -> dict:
    if not rebalances:
        raise ValueError("Scoring requires at least one rebalance")
    initial = settings.simulation.initial_cash
    fee_rate = settings.simulation.fee_bps / 10_000
    policies = tuple(Policy) if lookup is not None else (Policy.BASELINE,)
    portfolios = {policy: Portfolio(initial, initial) for policy in policies}
    exhibits = set()
    evidence_issues: Counter = Counter()
    for rebalance in rebalances:
        snapshot = snapshots.build(rebalance)
        if lookup is not None and snapshot.filing is not None:
            exhibits.add(snapshot.filing.source_id)
        evidence = lookup(snapshot) if lookup is not None else EventResult()
        if evidence.issue:
            evidence_issues[evidence.issue] += 1

        decisions = {}
        for policy, portfolio in portfolios.items():
            decision = synthesize(run_id, snapshot, evidence, portfolio.exposure, policy, settings.strategy)
            append("decisions", decision)
            decisions[policy] = decision
            if decision.action == Action.NO_TRADE:
                portfolio.abstentions.update(decision.reasons)

        if Policy.FILTERED in decisions:
            filtered = decisions[Policy.FILTERED]
            price_ruling = decide(
                snapshot, filtered.indicators, evidence, filtered.prior_exposure, Policy.BASELINE, settings.strategy
            )
            if price_ruling.action == Action.BUY and filtered.action != Action.BUY:
                portfolios[Policy.FILTERED].blocked_entries += 1

        execution = rebalance.execution
        price = opening_price(snapshots.prices, execution)
        for policy, portfolio in portfolios.items():
            before = portfolio.mark(price)
            if outcome := portfolio.outcome(execution, before):
                append("outcomes", outcome)

            decision = decisions[policy]
            if fill := portfolio.trade(decision, execution, price, fee_rate):
                append("fills", fill)
            portfolio.mark(price)
            portfolio.previous = decision
            portfolio.interval_start_equity = before

    final_session = rebalances[-1].following_execution
    price = opening_price(snapshots.prices, final_session)
    for policy, portfolio in portfolios.items():
        portfolio.mark(price)
        if fill := portfolio.trade(decisions[policy], final_session, price, fee_rate, liquidation=True):
            append("fills", fill)
        if outcome := portfolio.outcome(final_session, portfolio.mark(price)):
            append("outcomes", outcome)

    metrics = {policy.value: portfolio.metrics(initial) for policy, portfolio in portfolios.items()}
    if lookup is None:
        return {"weeks": len(rebalances), "strategies": metrics}
    return {
        "weeks": len(rebalances),
        "distinct_exhibits": len(exhibits),
        "extraction_issues": dict(evidence_issues),
        "strategies": metrics,
        "net_return_difference": (
            metrics[Policy.FILTERED.value]["compounded_net_return"]
            - metrics[Policy.BASELINE.value]["compounded_net_return"]
        ),
    }
