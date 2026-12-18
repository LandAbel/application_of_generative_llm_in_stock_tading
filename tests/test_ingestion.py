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


def test_html_keeps_financial_row_labels_values_and_headers_together():
    html = b"""
    <p>Net sales (in millions)</p>
    <table>
      <tr><th></th><th><div>2025</div></th><th><div>2024</div></th></tr>
      <tr><td><div>iPhone</div></td><td>$</td><td><p>44,582</p></td><td>$</td><td>39,296</td></tr>
      <tr><td><div>Mac</div></td><td><div>8,046</div></td><td>7,009</td></tr>
    </table>
    <div>Fiscal quarter ended June 28, 2025.</div>
    """
    assert [passage.text for passage in extract_passages(html, ".htm")] == [
        "Net sales (in millions)", "2025 2024", "iPhone $ 44,582 $ 39,296",
        "Mac 8,046 7,009", "Fiscal quarter ended June 28, 2025.",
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
