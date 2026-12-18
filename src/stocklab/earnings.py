"""Verify and summarize comparable figures in Apple's earnings exhibits."""

import re
from datetime import datetime
from decimal import Decimal

from .models import (
    Accession,
    Citation,
    Contract,
    EventAnalysis,
    Filing,
    Passage,
    ReportedComparison,
    SourceQuote,
    Stance,
    Ticker,
    Uncertainty,
)


OPERATIONS = "CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS"
GEOGRAPHIES = ("Americas", "Europe", "Greater China", "Japan", "Rest of Asia Pacific")
PRODUCTS = ("iPhone", "Mac", "iPad", "Wearables, Home and Accessories", "Services")
CORE = {"Total net sales", "Diluted EPS"}
SECTION_METRICS = {
    "Net sales:": {"Total net sales": "Total net sales"},
    "Earnings per share:": {"Diluted": "Diluted EPS"},
    "Net sales by reportable segment:": {label: label for label in GEOGRAPHIES},
    "Net sales by category:": {label: label for label in PRODUCTS},
}
QUARTER_HEADER = re.compile(r"Three Months Ended(?: (?:Six|Nine|Twelve) Months Ended)?")
DATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")
WEEKS = re.compile(r"\bquarter (?:had|included|contained) (\d{2}) weeks\b", re.I)
RECONCILIATION = re.compile(r"^RECONCILIATION OF (?:\d{4} )?NON-GAAP TO GAAP RESULTS", re.I)
AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
VALUES = re.compile(rf"(?:\$ )?(\({AMOUNT}\)|{AMOUNT})")


class EarningsSelection(Contract):
    ticker: Ticker
    accession: Accession
    evidence: tuple[SourceQuote, ...]


def source_quote(passage: Passage) -> SourceQuote:
    return SourceQuote(passage_id=passage.id, quote=passage.text)


def quarterly_values(text: str, label: str, columns: int) -> tuple[Decimal, Decimal] | None:
    prefix = rf"{re.escape(label)}(?: \(1\))? " if label == "Total net sales" else f"{re.escape(label)} "
    if not (match := re.match(prefix, text)):
        return None
    values = text[match.end():]
    if not re.fullmatch(rf"{VALUES.pattern}(?: {VALUES.pattern}){{{columns - 1}}}", values):
        return None

    def decimal(value: str) -> Decimal:
        return Decimal(value.replace(",", "").replace("(", "-").replace(")", ""))

    current, prior, *_ = VALUES.findall(values)
    return decimal(current), decimal(prior)


def quarterly_comparisons(filing: Filing) -> tuple[tuple[ReportedComparison, ...], SourceQuote | None]:
    passages = filing.passages
    sections = [index for index, passage in enumerate(passages) if passage.text.upper().startswith(OPERATIONS)]
    if len(sections) != 1:
        return (), None
    start = sections[0] + 1
    end = next(
        (index for index in range(start, len(passages))
         if passages[index].text.upper().startswith(("CONDENSED CONSOLIDATED", "RECONCILIATION OF"))),
        len(passages),
    )
    statement = passages[start:end]
    headers = [i for i, passage in enumerate(statement[:-1]) if QUARTER_HEADER.fullmatch(passage.text)]
    if len(headers) != 1:
        return (), None
    header_index = headers[0]
    if not any(
        item.text.lower().startswith("(in millions") and re.search(r"\bper[- ]share amounts\b", item.text, re.I)
        for item in statement[:header_index]
    ):
        return (), None
    header = statement[header_index + 1]
    dates = DATE.findall(header.text)
    columns = 2 if statement[header_index].text == "Three Months Ended" else 4
    if len(dates) != columns or " ".join(dates) != header.text:
        return (), None
    try:
        current_date, prior_date, *_ = [datetime.strptime(value, "%B %d, %Y").date() for value in dates]
    except ValueError:
        return (), None
    if current_date != filing.metadata.period_end or not 350 <= (current_date - prior_date).days <= 380:
        return (), None

    comparisons = []
    section = None
    for passage in statement[header_index + 2:]:
        label = passage.text.removeprefix("(1) ")
        if label.endswith(":"):
            section = label
            continue
        for row_label, metric in SECTION_METRICS.get(section, {}).items():
            if (pair := quarterly_values(passage.text, row_label, columns)) is None:
                continue
            current, prior = pair
            change = ((current - prior) / prior * 100).quantize(Decimal(".01")) if prior > 0 else None
            comparisons.append(ReportedComparison(
                source=source_quote(passage),
                metric=metric,
                unit="USD per share" if metric == "Diluted EPS" else "USD millions",
                current_period_end=current_date,
                prior_period_end=prior_date,
                current=current,
                prior=prior,
                change_pct=change,
            ))
    if len({item.metric for item in comparisons}) != len(comparisons):
        return (), None
    return tuple(comparisons), source_quote(header)


def verify_selection(filing: Filing, selection: EarningsSelection) -> tuple[EventAnalysis | None, str | None]:
    if selection.ticker != filing.metadata.ticker or selection.accession != filing.metadata.accession:
        return None, "evidence_identity_mismatch"
    comparisons, header = quarterly_comparisons(filing)
    choices = {comparison.source.passage_id: comparison for comparison in comparisons}
    if not CORE.issubset({comparison.metric for comparison in comparisons}):
        return None, "evidence_comparison_unverified"

    passages = {passage.id: passage.text for passage in filing.passages}
    citations = []
    selected = set()
    for quote in selection.evidence:
        if quote.passage_id not in passages:
            return None, "evidence_passage_unknown"
        if quote.quote != passages[quote.passage_id]:
            return None, "evidence_quote_mismatch"
        comparison = choices.get(quote.passage_id)
        if comparison is None:
            return None, "evidence_comparison_unverified"
        if comparison.metric in selected:
            return None, "evidence_comparison_duplicate"
        selected.add(comparison.metric)
        citations.append(Citation(
            **quote.model_dump(),
            interpretation=(
                f"{comparison.metric}: {comparison.current} vs {comparison.prior} "
                f"{comparison.unit}, reported quarter over prior-year quarter."
            ),
            direction=(
                "favorable" if comparison.current > comparison.prior
                else "unfavorable" if comparison.current < comparison.prior else "neutral"
            ),
        ))
    if not CORE.issubset(selected):
        return None, "evidence_core_comparisons_missing"

    adjustment = next((p for p in filing.passages if RECONCILIATION.match(p.text)), None)
    unequal_weeks = next((p for p in filing.passages if len(set(WEEKS.findall(p.text))) > 1), None)
    full_coverage = CORE | set(GEOGRAPHIES) | set(PRODUCTS)
    if {item.metric for item in comparisons} != full_coverage:
        uncertainty, reason = Uncertainty.HIGH, "The complete set of quarterly sales comparisons could not be verified."
    elif adjustment is not None:
        uncertainty, reason = Uncertainty.HIGH, "The exhibit includes an adjusted-results reconciliation. Review EPS comparability."
    elif unequal_weeks is not None:
        uncertainty, reason = Uncertainty.HIGH, "The exhibit reports different week counts for the two fiscal quarters."
    elif any(item.change_pct is None for item in comparisons):
        uncertainty, reason = Uncertainty.HIGH, "A reported comparison lacks a positive prior-year base."
    else:
        uncertainty, reason = Uncertainty.LOW, "Reported comparisons and quarter dates were verified."

    stance = Stance.MIXED
    core = [item for item in comparisons if item.metric in CORE]
    if uncertainty == Uncertainty.LOW:
        if all(item.current > item.prior for item in core) and all(item.current >= item.prior for item in comparisons):
            stance = Stance.SUPPORTIVE
        elif all(item.current < item.prior for item in core) and all(item.current <= item.prior for item in comparisons):
            stance = Stance.ADVERSE

    return EventAnalysis(
        ticker=selection.ticker,
        accession=selection.accession,
        evidence=tuple(citations),
        interpretation=" ".join(
            f"{item.metric} was {item.current} versus {item.prior} {item.unit} a year earlier."
            for item in core
        ),
        stance=stance,
        uncertainty=uncertainty,
        uncertainty_reason=reason,
        comparisons=comparisons,
        comparison_header=header,
        basis_notes=tuple(source_quote(item) for item in (adjustment, unequal_weeks) if item is not None),
    ), None
