"""Input, snapshot, model output, and decision contracts."""

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal, Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints


NonEmpty = Annotated[str, StringConstraints(min_length=1)]
Ticker = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9.-]{0,9}$")]
CIK = Annotated[str, StringConstraints(pattern=r"^[0-9]{10}$")]
Accession = Annotated[str, StringConstraints(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")]
PositivePrice = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FilingMetadata(Contract):
    ticker: Ticker
    cik: CIK
    accession: Accession
    form: Literal["8-K", "8-K/A"]
    item: Literal["2.02"]
    exhibit: Literal["99.1"]
    period_end: date
    filing_date: date
    accepted_at: AwareDatetime
    published_at: Optional[AwareDatetime] = None
    source_url: HttpUrl
    retrieved_at: AwareDatetime
    file: NonEmpty


class Provenance(Contract):
    source_url: HttpUrl
    retrieved_at: Optional[AwareDatetime]
    path: NonEmpty
    sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    extraction_version: NonEmpty


class Passage(Contract):
    id: NonEmpty
    text: NonEmpty


class Filing(Contract):
    metadata: FilingMetadata
    provenance: Provenance
    passages: tuple[Passage, ...]

    @property
    def source_id(self) -> str:
        return "sec:" + self.metadata.accession


class MarketBar(Contract):
    session: date
    ticker: Ticker
    open: PositivePrice
    close: PositivePrice
    currency: Literal["USD"]
    price_basis: Literal["split_only"]


class Snapshot(Contract):
    ticker: Ticker
    session: date
    cutoff: AwareDatetime
    closes: tuple[PositivePrice, ...]
    market_issue: Optional[str] = None
    price_source_id: NonEmpty
    filing: Optional[Filing] = None
    filing_eligible_at: Optional[AwareDatetime] = None
    filing_age_days: Optional[int] = None


class Indicators(Contract):
    close: PositivePrice
    sma: PositivePrice
    rsi: Annotated[float, Field(ge=0, le=100)]


class Stance(str, Enum):
    SUPPORTIVE = "supportive"
    MIXED = "mixed"
    ADVERSE = "adverse"


class Uncertainty(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SourceQuote(Contract):
    passage_id: NonEmpty
    quote: NonEmpty


class Citation(SourceQuote):
    interpretation: NonEmpty
    direction: Literal["favorable", "unfavorable", "neutral"]


class ReportedComparison(Contract):
    source: SourceQuote
    metric: NonEmpty
    unit: Literal["USD millions", "USD per share"]
    basis: Literal["reported GAAP"] = "reported GAAP"
    current_period_end: date
    prior_period_end: date
    current: Decimal
    prior: Decimal
    change_pct: Optional[Decimal]


class EventAnalysis(Contract):
    ticker: Ticker
    accession: Accession
    evidence: tuple[Citation, ...]
    interpretation: NonEmpty
    stance: Stance
    uncertainty: Uncertainty
    uncertainty_reason: NonEmpty
    comparisons: tuple[ReportedComparison, ...] = ()
    comparison_header: Optional[SourceQuote] = None
    basis_notes: tuple[SourceQuote, ...] = ()


class EventResult(Contract):
    key: Optional[str] = None
    analysis: Optional[EventAnalysis] = None
    issue: Optional[str] = None


class Action(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    NO_TRADE = "NO_TRADE"


class Policy(str, Enum):
    FILTERED = "filtered"
    BASELINE = "price_only"


class Decision(Contract):
    decision_id: NonEmpty
    run_id: NonEmpty
    policy: Policy
    ticker: Ticker
    session: date
    cutoff: AwareDatetime
    prior_exposure: Literal[0, 1]
    target_exposure: Literal[0, 1]
    indicators: Optional[Indicators]
    action: Action
    reasons: tuple[str, ...]
    uncertainty: Optional[Uncertainty]
    uncertainty_reason: Optional[str]
    source_ids: tuple[str, ...]
    filing_age_days: Optional[int] = None
    event_key: Optional[str] = None
