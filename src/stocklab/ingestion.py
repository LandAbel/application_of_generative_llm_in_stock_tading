"""Archive local price and filing inputs and prepare their records."""

import hashlib
import json
from datetime import date, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

import pandas as pd
from pydantic import ValidationError

from .models import Filing, FilingMetadata, MarketBar, Passage, Provenance
from .settings import Asset, PriceSettings, Settings, config_for_archive


PRICE_COLUMNS = {"ticker", "session", "open", "close", "currency", "price_basis"}
EXTRACTION_VERSION = "exhibit-blocks-v2"


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def local_path(parent: Path, relative: str) -> Path:
    candidate = Path(relative)
    if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
        raise ValueError(f"Expected a relative input path: {relative}")
    path = (parent / candidate).resolve()
    if not path.is_relative_to(parent.resolve()) or path == parent.resolve():
        raise ValueError(f"Input path escapes its directory: {relative}")
    return path


def filing_entries(content: bytes) -> list:
    entries = json.loads(content.decode("utf-8-sig"))
    if not isinstance(entries, list):
        raise ValueError("The filings manifest must be a JSON array")
    return entries


def archive_inputs(settings: Settings, config: bytes, directory: Path) -> dict[str, str]:
    contents = {
        "config.toml": config_for_archive(config),
        "prices.csv": settings.paths.prices.read_bytes(),
        "filings.json": settings.paths.filings.read_bytes(),
        "prompt.md": settings.paths.prompt.read_bytes(),
        "schema.json": settings.paths.event_schema.read_bytes(),
    }
    for row in filing_entries(contents["filings.json"]):
        if isinstance(row, dict) and isinstance(row.get("file"), str):
            try:
                exhibit = local_path(settings.paths.filings.parent, row["file"])
            except ValueError:
                continue
            if exhibit.is_file():
                relative = Path(row["file"]).as_posix()
                contents["exhibits/" + relative] = exhibit.read_bytes()

    hashes = {}
    for name, content in contents.items():
        target = local_path(directory, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        hashes[name] = digest(content)
    return hashes


class PriceSeries:
    def __init__(self, path: Path, asset: Asset, settings: PriceSettings, sha256: str):
        self.asset = asset
        self.settings = settings
        self.provenance = Provenance(
            source_url=settings.source_url,
            retrieved_at=(
                settings.retrieved_at.astimezone(timezone.utc) if settings.retrieved_at else None
            ),
            path="inputs/prices.csv",
            sha256=sha256,
            extraction_version="normalized-prices-v1",
        )
        frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        if missing := PRICE_COLUMNS - set(frame.columns):
            raise ValueError("Price CSV is missing columns: " + ", ".join(sorted(missing)))
        self.rows: dict[date, Optional[dict]] = {}
        for number, row in enumerate(frame.to_dict("records"), start=2):
            try:
                session = date.fromisoformat(row["session"])
                if session.isoformat() != row["session"]:
                    raise ValueError("Expected YYYY-MM-DD")
            except ValueError as exc:
                raise ValueError(f"Invalid price session on CSV line {number}") from exc
            self.rows[session] = None if session in self.rows else row

    def row_for(self, session: date) -> tuple[Optional[dict], Optional[str]]:
        if session not in self.rows:
            return None, "price_session_missing"
        row = self.rows[session]
        if row is None:
            return None, "price_session_duplicate"
        if row["ticker"] != self.asset.ticker or row["currency"] != self.asset.currency:
            return None, "price_identity_mismatch"
        if row["price_basis"] != "split_only" or not self.settings.split_adjustments_verified:
            return None, "price_basis_unverified"
        return row, None

    def completed_bar(self, session: date) -> tuple[Optional[MarketBar], Optional[str]]:
        row, issue = self.row_for(session)
        if row is None:
            return None, issue
        if not row["close"].strip():
            return None, "price_close_missing"
        try:
            return MarketBar.model_validate({key: row[key] for key in PRICE_COLUMNS}), None
        except ValidationError:
            return None, "price_bar_invalid"


class ExhibitHTML(HTMLParser):
    blocks = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "section"}
    hidden = {"head", "style", "script", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self.current: list[str] = []
        self.ignored: list[str] = []
        self.table_rows = [False]

    def flush(self) -> None:
        if paragraph := " ".join("".join(self.current).split()):
            self.paragraphs.append(paragraph)
        self.current.clear()

    def block_boundary(self) -> None:
        if self.table_rows[-1]:
            self.current.append(" ")
        else:
            self.flush()

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.ignored.append(tag)
        elif not self.ignored:
            if tag == "table":
                self.flush()
                self.table_rows.append(False)
            elif tag == "tr":
                self.flush()
                self.table_rows[-1] = True
            elif tag in self.blocks:
                self.block_boundary()
            elif tag in {"th", "td"}:
                self.current.append(" ")

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored[-1]:
                self.ignored.pop()
        elif tag == "table":
            self.flush()
            if len(self.table_rows) > 1:
                self.table_rows.pop()
        elif tag == "tr":
            self.flush()
            self.table_rows[-1] = False
        elif tag in self.blocks:
            self.block_boundary()

    def handle_data(self, data):
        if not self.ignored:
            self.current.append(data)


def extract_passages(content: bytes, suffix: str) -> tuple[Passage, ...]:
    text = content.decode("utf-8-sig")
    if suffix.lower() in {".htm", ".html"}:
        parser = ExhibitHTML()
        parser.feed(text)
        parser.close()
        parser.flush()
        paragraphs = parser.paragraphs
    elif suffix.lower() == ".txt":
        paragraphs = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    else:
        raise ValueError("Exhibits must be UTF-8 HTML or plain text")
    return tuple(
        Passage(id=f"P{index}", text=paragraph)
        for index, paragraph in enumerate(paragraphs, start=1)
    )


def read_filings(directory: Path, asset: Asset) -> tuple[tuple[Filing, ...], list[dict]]:
    entries = filing_entries((directory / "filings.json").read_bytes())
    issues = []
    filings: dict[str, Filing] = {}
    seen = set()
    for index, row in enumerate(entries, start=1):
        try:
            meta = FilingMetadata.model_validate(row)
            if meta.accession in seen:
                filings.pop(meta.accession, None)
                raise ValueError("Duplicate accession")
            seen.add(meta.accession)
            if meta.ticker != asset.ticker or meta.cik != asset.cik:
                raise ValueError("Filing issuer mismatch")
            expected_directory = f"/Archives/edgar/data/{int(meta.cik)}/{meta.accession.replace('-', '')}/"
            if (
                meta.source_url.scheme != "https"
                or meta.source_url.host not in {"www.sec.gov", "sec.gov"}
                or not (meta.source_url.path or "").startswith(expected_directory)
            ):
                raise ValueError("Filing URL must match the SEC issuer and accession")
            if (
                meta.period_end > meta.filing_date
                or meta.retrieved_at < meta.accepted_at
                or (meta.published_at and meta.retrieved_at < meta.published_at)
            ):
                raise ValueError("Inconsistent filing dates")
            meta = meta.model_copy(update={
                "accepted_at": meta.accepted_at.astimezone(timezone.utc),
                "retrieved_at": meta.retrieved_at.astimezone(timezone.utc),
                "published_at": meta.published_at.astimezone(timezone.utc) if meta.published_at else None,
            })
            exhibit = local_path(directory / "exhibits", meta.file)
            content = exhibit.read_bytes()
            passages = extract_passages(content, exhibit.suffix)
            if not passages:
                raise ValueError("No passages found in exhibit")
            filings[meta.accession] = Filing(
                metadata=meta,
                passages=passages,
                provenance=Provenance(
                    source_url=meta.source_url,
                    retrieved_at=meta.retrieved_at,
                    path="inputs/" + exhibit.relative_to(directory.resolve()).as_posix(),
                    sha256=digest(content),
                    extraction_version=EXTRACTION_VERSION,
                ),
            )
        except (ValueError, OSError) as exc:
            issues.append({"manifest_entry": index, "issue": str(exc)})
    return tuple(filings.values()), issues
