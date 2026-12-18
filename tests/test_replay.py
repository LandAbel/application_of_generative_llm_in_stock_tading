import json
import tomllib

import httpx

from stocklab.cli import main
from stocklab.events import EventExtractor


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_log(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_reviewed_comparison_replays_offline(config_path, fixture_dir, settings, monkeypatch, capsys):
    secret = "sk-fixture-local-credential"
    config = config_path.read_text(encoding="utf-8")
    config_path.write_text(config.replace("[model]\n", f'[model]\napi_key = "{secret}"\n'), encoding="utf-8")
    raw = (fixture_dir / "model_response_valid.json").read_text(encoding="utf-8")
    requests = []
    create_client = EventExtractor.client

    def model(request):
        payload = json.loads(request.content)
        source = json.loads(payload["messages"][1]["content"])
        requests.append(source)
        assert set(source) == {"ticker", "accession", "passages"}
        assert "tools" not in payload
        assert request.headers["authorization"] == f"Bearer {secret}"
        assert secret.encode("ascii") not in request.content
        return httpx.Response(200, json={
            "model": payload["model"],
            "choices": [{"finish_reason": "stop", "message": {"content": raw}}],
        })

    def cli(*args):
        return main(["--config", str(config_path), *args])

    def authenticated_mock(extractor):
        with create_client(extractor) as client:
            return httpx.Client(headers=client.headers, transport=httpx.MockTransport(model))

    monkeypatch.setattr(EventExtractor, "client", authenticated_mock)
    assert cli("extract", "--run-id", "evidence", "--phase", "test") == 0
    assert len(requests) == 1
    runs = settings.paths.runs
    [record] = read_log(runs / "evidence/extractions.jsonl")
    assert record["issue"] is None
    assert record["decision_support"]["stance"] == "supportive"
    assert record["decision_support"]["comparisons"][0]["change_pct"] == "8.00"

    def unexpected_client(_):
        raise AssertionError("This operation must run offline")

    monkeypatch.setattr(EventExtractor, "client", unexpected_client)
    assert cli("evaluate", "--source-run", "evidence", "--run-id", "unreviewed") == 0
    first = read_log(runs / "unreviewed/decisions.jsonl")[0]
    assert (first["action"], first["reasons"]) == ("NO_TRADE", ["evidence_unreviewed"])
    assert cli("review", "--run-id", "evidence", "--key", record["key"], "--verdict", "approved",
               "--note", "Compared both quotes and their interpretation with the source.") == 0
    assert cli("evaluate", "--source-run", "evidence", "--run-id", "comparison") == 0
    assert cli("replay", "--source-run", "comparison", "--run-id", "replay") == 0
    assert read_json(runs / "comparison/metrics.json") == read_json(runs / "replay/metrics.json")
    first = read_log(runs / "comparison/decisions.jsonl")[0]
    assert first["action"] == "BUY"

    for path in runs.rglob("*"):
        if path.is_file():
            assert secret.encode("ascii") not in path.read_bytes()
    archived = tomllib.loads((runs / "evidence/inputs/config.toml").read_text(encoding="utf-8"))
    assert "api_key" not in archived["model"]

    (runs / "comparison/inputs/prices.csv").write_text("tampered", encoding="utf-8")
    assert cli("replay", "--source-run", "comparison", "--run-id", "tampered") == 1
    captured = capsys.readouterr()
    assert "Source input hash mismatch: prices.csv" in captured.err
    assert secret not in captured.out + captured.err


def test_misplaced_api_key_is_not_echoed_or_archived(config_path, settings, capsys):
    secret = "sk-fixture-misplaced-credential"
    config = config_path.read_text(encoding="utf-8")
    config_path.write_text(config.replace('api_key_env = "OPENAI_API_KEY"', f'api_key_env = "{secret}"'), encoding="utf-8")
    assert main(["--config", str(config_path), "baseline", "--phase", "test", "--run-id", "invalid"]) == 1
    captured = capsys.readouterr()
    assert "api_key_env" in captured.err
    assert secret not in captured.out + captured.err
    assert not settings.paths.runs.exists()


def test_baseline_offline_and_replay_omit_the_comparison(config_path, settings, monkeypatch):
    def unexpected_client(_):
        raise AssertionError("The baseline needs no model")

    monkeypatch.setattr(EventExtractor, "client", unexpected_client)
    args = ["--config", str(config_path)]
    assert main(args + ["baseline", "--phase", "test", "--run-id", "baseline"]) == 0
    assert main(args + ["replay", "--source-run", "baseline", "--run-id", "baseline-replay"]) == 0
    metrics = read_json(settings.paths.runs / "baseline/metrics.json")
    assert set(metrics) == {"weeks", "strategies"}
    assert metrics["strategies"].keys() == {"price_only"}
    assert metrics == read_json(settings.paths.runs / "baseline-replay/metrics.json")
