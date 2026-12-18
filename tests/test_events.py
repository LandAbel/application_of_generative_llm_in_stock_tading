import json
from datetime import timedelta

import httpx
import pytest

from stocklab.events import Extraction, Review
from stocklab.ingestion import extract_passages


@pytest.fixture
def payload(fixture_dir):
    return json.loads((fixture_dir / "model_response_valid.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("changes", "reason"), [
    ({"ticker": "MSFT"}, "evidence_identity_mismatch"),
    ({"accession": "0000320193-23-990105"}, "evidence_identity_mismatch"),
    ({"timestamp": "2023-11-30T12:00:00Z"}, "model_schema_invalid"),
    ({"evidence": []}, "evidence_unsupported"),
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
    passages = extract_passages(
        b"<table><tr><td><div>iPhone</div></td><td>$ 44,582</td><td>$ 39,296</td></tr>"
        b"<tr><td><div>Mac</div></td><td>8,046</td><td>7,009</td></tr></table>",
        ".htm",
    )
    filing = filing.model_copy(update={"passages": passages})
    payload["evidence"] = [{
        "passage_id": "P1",
        "quote": "iPhone $ 44,582 $ 39,296",
        "interpretation": "iPhone sales grew over the comparison period.",
        "direction": "favorable",
    }]
    analysis, issue = extractor.verify(filing, json.dumps(payload))
    assert analysis is not None
    assert issue is None

    payload["evidence"][0]["quote"] = "iPhone $ 44,582 $ 39,296 Mac 8,046"
    assert extractor.verify(filing, json.dumps(payload)) == (None, "evidence_quote_mismatch")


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
