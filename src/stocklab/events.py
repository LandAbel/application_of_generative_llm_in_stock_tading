"""Model extraction, citation verification, and offline evidence lookup."""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

import httpx
from jsonschema import Draft202012Validator
from pydantic import AwareDatetime
from referencing import Registry

from .earnings import EarningsSelection, verify_selection
from .ingestion import digest
from .models import Contract, EventAnalysis, EventResult, Filing, Snapshot, Stance, Uncertainty
from .settings import ModelSettings


class Extraction(Contract):
    key: str
    source_id: str
    request: dict
    raw_response: Optional[str] = None
    provider_model: Optional[str] = None
    issue: Optional[str] = None
    decision_support: Optional[EventAnalysis] = None


class Review(Contract):
    key: str
    verdict: Literal["approved", "rejected"]
    note: str
    reviewed_at: AwareDatetime


def canonical_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


class EventExtractor:
    def __init__(self, model: ModelSettings, prompt_path: Path, schema_path: Path):
        self.model = model
        self.prompt = prompt_path.read_text(encoding="utf-8-sig")
        self.schema = json.loads(schema_path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
        if not self.prompt.strip():
            raise ValueError("The event extraction prompt is empty")
        Draft202012Validator.check_schema(self.schema)
        self.validator = Draft202012Validator(self.schema, registry=Registry())

    def request_for(self, filing: Filing) -> tuple[str, dict]:
        passages = {
            "ticker": filing.metadata.ticker,
            "accession": filing.metadata.accession,
            "passages": [passage.model_dump() for passage in filing.passages],
        }
        request = {
            "model": self.model.revision,
            "messages": [
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": canonical_json(passages)},
            ],
            "temperature": self.model.temperature,
            "max_completion_tokens": self.model.max_completion_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "earnings_evidence", "strict": True, "schema": self.schema},
            },
        }
        cache_input = {
            "exhibit_sha256": filing.provenance.sha256,
            "extraction_version": filing.provenance.extraction_version,
            "prompt_version": self.model.prompt_version,
            "endpoint": str(self.model.endpoint),
            "timeout_seconds": self.model.timeout_seconds,
            "request": request,
        }
        return digest(canonical_json(cache_input).encode("utf-8")), request

    def client(self) -> httpx.Client:
        headers = {}
        api_key = None
        if self.model.api_key is not None:
            api_key = self.model.api_key.get_secret_value()
        elif self.model.api_key_env:
            api_key = os.environ.get(self.model.api_key_env)
            if api_key is None:
                raise ValueError(f"Set the model credential environment variable {self.model.api_key_env}")
        if api_key is not None:
            token = api_key.strip()
            if not token or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("The model API key must be a non-empty ASCII token")
            headers["Authorization"] = f"Bearer {token}"
        return httpx.Client(headers=headers, timeout=self.model.timeout_seconds)

    def extract(self, client: httpx.Client, filing: Filing) -> Extraction:
        key, request = self.request_for(filing)
        record = Extraction(key=key, source_id=filing.source_id, request=request)
        try:
            response = client.post(str(self.model.endpoint), json=request)
            response.raise_for_status()
        except httpx.TimeoutException:
            return record.model_copy(update={"issue": "model_timeout"})
        except httpx.HTTPStatusError as exc:
            return record.model_copy(update={"issue": f"model_http_{exc.response.status_code}"})
        except httpx.RequestError:
            return record.model_copy(update={"issue": "model_connection_error"})

        try:
            envelope = response.json()
            provider_model = envelope["model"]
            choice = envelope["choices"][0]
            message = choice["message"]
            content = message.get("content")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return record.model_copy(update={"issue": "model_envelope_invalid"})
        credential = client.headers.get("Authorization", "").removeprefix("Bearer ")
        if credential and any(
            credential in field for field in (content, provider_model) if isinstance(field, str)
        ):
            return record.model_copy(update={"issue": "model_response_contains_credentials"})
        if isinstance(content, str):
            record = record.model_copy(update={"raw_response": content})
        if isinstance(provider_model, str):
            record = record.model_copy(update={"provider_model": provider_model})
        if provider_model != self.model.revision:
            issue = "model_revision_mismatch"
        elif message.get("refusal"):
            issue = "model_refusal"
        elif choice.get("finish_reason") != "stop":
            issue = "model_response_incomplete"
        else:
            analysis, issue = self.verify(filing, record.raw_response)
            if analysis is not None and analysis.comparisons:
                record = record.model_copy(update={"decision_support": analysis})
        return record.model_copy(update={"issue": issue})

    def verify(
        self, filing: Filing, raw: Optional[str]
    ) -> tuple[Optional[EventAnalysis], Optional[str]]:
        if raw is None:
            return None, "model_response_missing"
        try:
            payload = json.loads(raw, object_pairs_hook=unique_fields)
            if not self.validator.is_valid(payload):
                return None, "model_schema_invalid"
            if self.schema.get("title") == "QuarterlyEvidenceSelection":
                return verify_selection(filing, EarningsSelection.model_validate(payload))
            analysis = EventAnalysis.model_validate(payload)
        except ValueError:
            return None, "model_schema_invalid"
        if analysis.ticker != filing.metadata.ticker or analysis.accession != filing.metadata.accession:
            return None, "evidence_identity_mismatch"
        if not analysis.interpretation.strip() or not analysis.uncertainty_reason.strip():
            return None, "evidence_unsupported"
        passages = {passage.id: passage.text for passage in filing.passages}
        for citation in analysis.evidence:
            if citation.passage_id not in passages:
                return None, "evidence_passage_unknown"
            if not citation.quote.strip() or citation.quote not in passages[citation.passage_id]:
                return None, "evidence_quote_mismatch"
            if not citation.interpretation.strip():
                return None, "evidence_unsupported"
        directions = {citation.direction for citation in analysis.evidence}
        if (
            (analysis.stance == Stance.SUPPORTIVE and "favorable" not in directions)
            or (analysis.stance == Stance.ADVERSE and "unfavorable" not in directions)
            or (not directions and analysis.uncertainty != Uncertainty.HIGH)
        ):
            return None, "evidence_unsupported"
        return analysis, None

    def from_saved(
        self,
        snapshot: Snapshot,
        records: dict[str, Extraction],
        reviews: dict[str, Review],
    ) -> EventResult:
        filing = snapshot.filing
        if filing is None:
            return EventResult(issue="filing_missing")
        key, request = self.request_for(filing)
        if not self._is_dated_at_cutoff(snapshot, filing):
            return EventResult(key=key, issue="evidence_after_cutoff")
        record = records.get(key)
        if record is None:
            return EventResult(key=key, issue="extraction_missing")
        if record.request != request or record.source_id != filing.source_id:
            return EventResult(key=key, issue="extraction_request_mismatch")
        if record.issue:
            return EventResult(key=key, issue=record.issue)
        if record.provider_model != self.model.revision:
            return EventResult(key=key, issue="model_revision_mismatch")
        analysis, issue = self.verify(filing, record.raw_response)
        if issue:
            return EventResult(key=key, issue=issue)
        if record.decision_support is not None and record.decision_support != analysis:
            return EventResult(key=key, issue="evidence_packet_mismatch")
        review = reviews.get(key)
        if review is None:
            return EventResult(key=key, issue="evidence_unreviewed")
        if review.verdict == "rejected":
            return EventResult(key=key, issue="evidence_review_rejected")
        return EventResult(key=key, analysis=analysis)

    @staticmethod
    def _is_dated_at_cutoff(snapshot: Snapshot, filing: Filing) -> bool:
        date_limit: datetime = snapshot.cutoff
        meta = filing.metadata
        return (
            snapshot.filing_eligible_at is not None
            and snapshot.filing_eligible_at <= date_limit
            and meta.filing_date <= snapshot.session
            and meta.accepted_at <= date_limit
            and (meta.published_at is None or meta.published_at <= date_limit)
            and meta.ticker == snapshot.ticker
        )
