"""Synthesize a decision record from information available at cutoff."""

from .indicators import calculate
from .models import Action, Decision, EventResult, Policy, Snapshot, Uncertainty
from .risk import decide
from .settings import StrategySettings


def synthesize(
    run_id: str,
    snapshot: Snapshot,
    evidence: EventResult,
    exposure: int,
    policy: Policy,
    rules: StrategySettings,
) -> Decision:
    indicators = calculate(snapshot, rules)
    ruling = decide(snapshot, indicators, evidence, exposure, policy, rules)
    filtered = policy == Policy.FILTERED
    analysis = evidence.analysis if filtered else None
    source_ids = [snapshot.price_source_id]
    if filtered and snapshot.filing is not None:
        source_ids.append(snapshot.filing.source_id)
    uncertainty = analysis.uncertainty if analysis else None
    uncertainty_reason = analysis.uncertainty_reason if analysis else None
    if ruling.action == Action.NO_TRADE:
        uncertainty = Uncertainty.HIGH
        uncertainty_reason = uncertainty_reason if ruling.reason == "evidence_uncertainty_high" else ruling.reason
    return Decision(
        decision_id=f"{run_id}:{policy.value}:{snapshot.session}",
        run_id=run_id,
        policy=policy,
        ticker=snapshot.ticker,
        session=snapshot.session,
        cutoff=snapshot.cutoff,
        prior_exposure=exposure,
        target_exposure=ruling.target_exposure,
        indicators=indicators,
        action=ruling.action,
        reasons=(ruling.reason,),
        uncertainty=uncertainty,
        uncertainty_reason=uncertainty_reason,
        source_ids=tuple(source_ids),
        filing_age_days=snapshot.filing_age_days if filtered else None,
        event_key=evidence.key if filtered else None,
    )
