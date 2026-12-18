import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from stocklab.events import Extraction, Review
from stocklab.models import Passage, Stance, Uncertainty


@pytest.fixture
def payload(fixture_dir):
    return json.loads((fixture_dir / "model_response_valid.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("changes", "reason"), [
    ({"ticker": "MSFT"}, "evidence_identity_mismatch"),
    ({"accession": "0000320193-23-990105"}, "evidence_identity_mismatch"),
    ({"timestamp": "2023-11-30T12:00:00Z"}, "model_schema_invalid"),
    ({"evidence": []}, "evidence_core_comparisons_missing"),
    ({"interpretation": "The installed base drove earnings."}, "model_schema_invalid"),
])
def test_rejects_invalid_model_fields(extractor, filing, payload, changes, reason):
    assert extractor.verify(filing, json.dumps(payload | changes)) == (None, reason)


def test_rejects_invalid_json_wrong_passage_and_invented_quote(extractor, filing, payload, fixture_dir):
    assert extractor.verify(filing, "{") == (None, "model_schema_invalid")
    payload["evidence"][0]["passage_id"] = "P999"
    assert extractor.verify(filing, json.dumps(payload)) == (None, "evidence_passage_unknown")
    raw = (fixture_dir / "model_response_invalid.json").read_text(encoding="utf-8")
    assert extractor.verify(filing, raw) == (None, "evidence_quote_mismatch")


def test_verifies_a_complete_table_row_but_rejects_cross_row_quotes(extractor, filing, payload):
    payload["evidence"].append({"passage_id": "P19", "quote": "iPhone $ 54 $ 50"})
    analysis, issue = extractor.verify(filing, json.dumps(payload))
    assert analysis is not None
    assert issue is None

    payload["evidence"][-1]["quote"] = "iPhone $ 54 $ 50 Mac 11"
    assert extractor.verify(filing, json.dumps(payload)) == (None, "evidence_quote_mismatch")


def test_packet_retains_counterevidence_even_when_model_omits_it(extractor, filing, payload):
    passages = tuple(
        p.model_copy(update={"text": "Greater China 14 15"}) if p.text.startswith("Greater China ") else p
        for p in filing.passages
    )
    analysis, issue = extractor.verify(filing.model_copy(update={"passages": passages}), json.dumps(payload))
    assert issue is None
    assert analysis.stance == Stance.MIXED
    assert {item.metric: item.change_pct for item in analysis.comparisons}["Greater China"] == Decimal("-6.67")


def test_accepts_the_units_wording_in_older_apple_exhibits(extractor, filing, payload):
    passages = tuple(
        p.model_copy(update={"text": p.text.replace("per-share amounts", "per share amounts")})
        for p in filing.passages
    )
    analysis, issue = extractor.verify(filing.model_copy(update={"passages": passages}), json.dumps(payload))
    assert issue is None
    assert len(analysis.comparisons) == 12


def test_share_counts_and_unverified_periods_cannot_supply_core_metrics(extractor, filing, payload):
    payload["evidence"][1] = {"passage_id": "P10", "quote": "Diluted 15,400 16,000"}
    assert extractor.verify(filing, json.dumps(payload)) == (None, "evidence_comparison_unverified")
    passages = tuple(
        p.model_copy(update={"text": "September 30, 2023 June 24, 2023"}) if p.id == "P4" else p
        for p in filing.passages
    )
    assert extractor.verify(filing.model_copy(update={"passages": passages}), json.dumps(payload)) == (
        None, "evidence_comparison_unverified",
    )


def test_preserves_reported_eps_and_surfaces_adjustment_basis(extractor, filing, payload):
    reconciliation = Passage(
        id="P27", text="RECONCILIATION OF NON-GAAP TO GAAP RESULTS OF OPERATIONS (Unaudited)",
    )
    analysis, issue = extractor.verify(filing.model_copy(
        update={"passages": (*filing.passages, reconciliation, Passage(id="P28", text="Diluted $ 2.45 $ 2.10"))},
    ), json.dumps(payload))
    assert issue is None
    eps = next(item for item in analysis.comparisons if item.metric == "Diluted EPS")
    assert (eps.current, eps.prior, eps.basis) == (Decimal("1.53"), Decimal("1.50"), "reported GAAP")
    assert analysis.basis_notes[0].passage_id == "P27"
    assert analysis.uncertainty == Uncertainty.HIGH


def test_exposes_unequal_quarter_lengths_in_the_evidence_packet(extractor, filing, payload):
    note = Passage(id="P27", text="The current quarter had 13 weeks, while the prior quarter had 14 weeks.")
    analysis, issue = extractor.verify(filing.model_copy(update={"passages": (*filing.passages, note)}), json.dumps(payload))
    assert issue is None
    assert analysis.basis_notes[0].quote == note.text
    assert analysis.uncertainty == Uncertainty.HIGH


def test_timeout_returns_a_record_without_approval(extractor, filing):
    def timeout(request):
        raise httpx.ReadTimeout("fixture", request=request)

    with httpx.Client(transport=httpx.MockTransport(timeout)) as client:
        record = extractor.extract(client, filing)
    assert record.issue == "model_timeout"
    assert record.raw_response is None


@pytest.mark.parametrize("field", ["content", "model"])
def test_discards_response_that_echoes_credential(extractor, filing, field):
    secret = "sk-fixture-echoed-credential"
    envelope = {
        "model": extractor.model.revision,
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
    }
    if field == "content":
        envelope["choices"][0]["message"]["content"] = secret
    else:
        envelope["model"] = secret
    with httpx.Client(
        headers={"Authorization": f"Bearer {secret}"},
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=envelope)),
    ) as client:
        record = extractor.extract(client, filing)
    assert record.issue == "model_response_contains_credentials"
    assert secret not in record.model_dump_json()


def test_offline_verification_requires_an_eligible_filing_and_review(extractor, filing, snapshot, payload):
    key, request = extractor.request_for(filing)
    response = Extraction(
        key=key, source_id=filing.source_id, request=request,
        provider_model=request["model"], raw_response=json.dumps(payload),
    )
    saved = {key: response}
    review = Review(key=key, verdict="approved", note="Checked against the exhibit", reviewed_at=snapshot.cutoff)
    assert extractor.from_saved(snapshot, {}, {}).issue == "extraction_missing"
    assert extractor.from_saved(snapshot, saved, {}).issue == "evidence_unreviewed"
    rejected = review.model_copy(update={"verdict": "rejected"})
    assert extractor.from_saved(snapshot, saved, {key: rejected}).issue == "evidence_review_rejected"
    assert extractor.from_saved(snapshot, saved, {key: review}).analysis is not None
    future = snapshot.model_copy(update={"filing_eligible_at": snapshot.cutoff + timedelta(seconds=1)})
    assert extractor.from_saved(future, saved, {key: review}).issue == "evidence_after_cutoff"
