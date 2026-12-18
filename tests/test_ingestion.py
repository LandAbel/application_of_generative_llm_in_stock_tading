import hashlib
import json

import pytest

from stocklab.ingestion import extract_passages, local_path, read_filings


def test_archived_inputs_match_manifest(archive, settings):
    directory, hashes = archive
    expected = {
        "config.toml", "prices.csv", "filings.json", "prompt.md", "schema.json",
        "exhibits/earnings_exhibit.txt",
    }
    assert hashes.keys() == expected
    assert hashes == {
        name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in expected
    }
    filings, problems = read_filings(directory, settings.asset)
    assert not problems
    assert filings[0].provenance.sha256 == hashes["exhibits/earnings_exhibit.txt"]
    assert filings[0].metadata.accepted_at.isoformat() == "2023-11-02T20:30:32+00:00"


def test_html_extracts_numbered_passages_and_excludes_script():
    html = b'<head><title>Hidden</title></head><p>Revenue\xa0 increased.</p><script>hidden</script><div>Costs rose.</div>'
    passages = extract_passages(html.replace(b"\xa0", b"&nbsp;"), ".htm")
    assert [(p.id, p.text) for p in passages] == [
        ("P1", "Revenue increased."),
        ("P2", "Costs rose."),
    ]

def test_excludes_wrong_issuer_unknown_date_and_duplicate(archive, settings):
    directory, _ = archive
    path = directory / "filings.json"
    [original] = json.loads(path.read_text(encoding="utf-8"))
    wrong_issuer = dict(original, accession="0000320193-23-990105", ticker="MSFT")
    unknown_date = dict(original, accepted_at="2023-11-02T16:30:32")
    path.write_text(json.dumps([original, wrong_issuer, unknown_date, original]), encoding="utf-8")
    filings, errors = read_filings(directory, settings.asset)
    assert not filings
    assert [entry["manifest_entry"] for entry in errors] == [2, 3, 4]
    assert "issuer mismatch" in errors[0]["issue"]
    assert "timezone" in errors[1]["issue"].lower()
    assert "Duplicate accession" in errors[2]["issue"]


def test_relative_exhibit_cannot_escape_directory(tmp_path):
    with pytest.raises(ValueError):
        local_path(tmp_path, "../prices.csv")
