import re
import shutil
from pathlib import Path

import pytest

from stocklab.events import EventExtractor
from stocklab.ingestion import PriceSeries, archive_inputs, read_filings
from stocklab.models import EventResult
from stocklab.settings import load_settings
from stocklab.validation import SnapshotBuilder


FIXTURES = Path(__file__).parent / "fixtures"
PROJECT = FIXTURES.parents[1]


@pytest.fixture
def fixture_dir():
    return FIXTURES


@pytest.fixture
def config_path(tmp_path):
    for folder in ("config", "data", "prompts"):
        (tmp_path / folder).mkdir()
    for name in ("prices.csv", "filings.json", "earnings_exhibit.txt"):
        shutil.copyfile(FIXTURES / name, tmp_path / "data" / name)
    for name in ("event_extraction.md", "event_extraction.schema.json"):
        shutil.copyfile(PROJECT / "prompts" / name, tmp_path / "prompts" / name)

    text = (PROJECT / "config/example.toml").read_text(encoding="utf-8")
    values = {
        "split_adjustments_verified": "true",
        "warmup_start": "2023-08-01",
        "development_start": "2023-10-01",
        "development_end": "2023-10-20",
        "test_start": "2023-11-03",
        "test_end": "2023-11-24",
    }
    for name, value in values.items():
        text = re.sub(rf"^{name} = .+$", f"{name} = {value}", text, flags=re.MULTILINE)
    text = text.replace("[prices]\n", "[prices]\nretrieved_at = 2024-01-15T12:00:00Z\n")
    path = tmp_path / "config/fixture.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def settings(config_path):
    return load_settings(config_path)


@pytest.fixture
def archive(tmp_path, settings, config_path):
    directory = tmp_path / "archive"
    hashes = archive_inputs(settings, config_path.read_bytes(), directory)
    return directory, hashes


@pytest.fixture
def market(archive, settings):
    directory, hashes = archive
    prices = PriceSeries(directory / "prices.csv", settings.asset, settings.prices, hashes["prices.csv"])
    filings, problems = read_filings(directory, settings.asset)
    assert not problems
    return SnapshotBuilder(settings, prices, filings)


@pytest.fixture
def snapshot(market):
    return market.build(market.rebalances("test")[0])


@pytest.fixture
def filing(snapshot):
    assert snapshot.filing is not None
    return snapshot.filing


@pytest.fixture
def extractor(settings):
    return EventExtractor(settings.model, settings.paths.prompt, settings.paths.event_schema)


@pytest.fixture
def approved(fixture_dir, extractor, filing):
    raw = (fixture_dir / "model_response_valid.json").read_text(encoding="utf-8")
    analysis, issue = extractor.verify(filing, raw)
    assert issue is None
    return EventResult(analysis=analysis)
