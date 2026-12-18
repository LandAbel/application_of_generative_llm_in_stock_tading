from stocklab.decisions import synthesize
from stocklab.models import Action, EventResult, Policy, Uncertainty


def test_decision_is_cutoff_scoped_and_links_available_sources(snapshot, approved, settings):
    evidence = approved.model_copy(update={"key": "fixture-extraction-key"})
    decision = synthesize("run", snapshot, evidence, 0, Policy.FILTERED, settings.strategy)
    assert decision.action == Action.BUY
    assert decision.decision_id == "run:filtered:2023-11-03"
    assert decision.cutoff == snapshot.cutoff
    assert decision.source_ids == (snapshot.price_source_id, snapshot.filing.source_id)
    assert decision.event_key == evidence.key
    assert decision.prior_exposure == 0
    assert decision.target_exposure == 1
    assert decision.uncertainty == Uncertainty.LOW


def test_price_only_uses_price_provenance(snapshot, approved, settings):
    decision = synthesize("run", snapshot, approved, 0, Policy.BASELINE, settings.strategy)
    assert decision.action == Action.BUY
    assert decision.source_ids == (snapshot.price_source_id,)
    assert decision.event_key is None


def test_failed_verification_preserves_exposure_and_reason(snapshot, settings):
    failed = EventResult(key="fixture-extraction-key", issue="evidence_quote_mismatch")
    decision = synthesize("run", snapshot, failed, 0, Policy.FILTERED, settings.strategy)
    assert decision.action == Action.NO_TRADE
    assert decision.target_exposure == decision.prior_exposure
    assert decision.reasons == ("evidence_quote_mismatch",)
    assert decision.uncertainty == Uncertainty.HIGH
