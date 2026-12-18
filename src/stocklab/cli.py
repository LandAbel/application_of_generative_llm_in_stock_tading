"""Archive inputs, collect reviewed evidence, score, and replay saved runs."""

import argparse
import json
import sys
from contextlib import ExitStack
from pathlib import Path

from jsonschema.exceptions import SchemaError

from .evaluator import MissingOpen, evaluate
from .events import EventExtractor, Extraction, Review
from .ingestion import PriceSeries, archive_inputs, read_filings
from .models import EventResult
from .runfiles import Run, now, runtime
from .settings import ModelSettings, load_settings
from .validation import SnapshotBuilder


def load_evidence(run: Run) -> tuple[dict[str, Extraction], dict[str, Review]]:
    extractions = {}
    for row in run.log_records("extractions"):
        extraction = Extraction.model_validate(row)
        if extraction.key in extractions:
            raise ValueError(f"Duplicate extraction: {extraction.key}")
        extractions[extraction.key] = extraction
    reviews = {}
    for row in run.log_records("reviews"):
        review = Review.model_validate(row)
        if review.key not in extractions or not review.note.strip():
            raise ValueError(f"Invalid review: {review.key}")
        reviews[review.key] = review
    return extractions, reviews


def prepare(run: Run, phase: str, hashes: dict, *, model: ModelSettings | None = None):
    settings = load_settings(run.inputs / "config.toml")
    prices = PriceSeries(run.inputs / "prices.csv", settings.asset, settings.prices, hashes["prices.csv"])
    filings, issues = read_filings(run.inputs, settings.asset)
    snapshots = SnapshotBuilder(settings, prices, filings)
    rebalances = snapshots.rebalances(phase)
    extractor = EventExtractor(model or settings.model, run.inputs / "prompt.md", run.inputs / "schema.json")
    provenance = {
        "price_source": prices.provenance.model_dump(mode="json"),
        "filing_sources": [
            {
                "source_id": filing.source_id,
                "metadata": filing.metadata.model_dump(mode="json"),
                "provenance": filing.provenance.model_dump(mode="json"),
            }
            for filing in filings
        ],
        "filing_issues": issues,
        "first_cutoff": rebalances[0].cutoff.isoformat(),
        "last_cutoff": rebalances[-1].cutoff.isoformat(),
        "final_liquidation_open": rebalances[-1].following_execution.opens_at.isoformat(),
    }
    return settings, snapshots, rebalances, extractor, provenance


def manifest(run: Run, mode: str, phase: str, hashes: dict, **fields) -> None:
    run.write(
        "manifest",
        {
            "run_id": run.id,
            "mode": mode,
            "phase": phase,
            "created_at": now().isoformat(),
            "inputs_sha256": hashes,
            "runtime": runtime(),
            **fields,
        },
    )


def require_complete(run: Run, *modes: str) -> dict:
    provenance = run.read("manifest")
    if provenance["mode"] not in modes or run.read("status")["state"] != "complete":
        raise ValueError(f"Run {run.id} must be a completed {' or '.join(modes)} run")
    return provenance


def extract_phase(run: Run, args, settings, config: bytes) -> None:
    if args.reuse_evidence == run.id:
        raise ValueError("Use a new run ID for extraction")
    cached, reviews = {}, {}
    if args.reuse_evidence:
        source = Run.named(settings.paths.runs, args.reuse_evidence)
        require_complete(source, "extract")
        cached, reviews = load_evidence(source)

    hashes = archive_inputs(settings, config, run.inputs)
    frozen, snapshots, rebalances, extractor, provenance = prepare(run, args.phase, hashes, model=settings.model)
    manifest(run, "extract", args.phase, hashes, reused_from=args.reuse_evidence, **provenance)
    seen = set()
    with ExitStack() as stack:
        client = None
        for rebalance in rebalances:
            snapshot = snapshots.build(rebalance)
            if snapshot.filing is None or snapshot.filing_age_days > frozen.strategy.max_filing_age_days:
                continue
            filing = snapshot.filing
            key, request = extractor.request_for(filing)
            if key in seen:
                continue
            seen.add(key)
            run.log("requests", {"key": key, "source_id": filing.source_id, "request": request})
            saved = extractor.from_saved(snapshot, cached, reviews)
            if (
                saved.analysis is not None
                or saved.issue in {"evidence_unreviewed", "evidence_review_rejected"}
            ):
                record = cached[key]
                run.log("extractions", record)
                if key in reviews:
                    run.log("reviews", reviews[key])
            else:
                if client is None:
                    client = stack.enter_context(extractor.client())
                record = extractor.extract(client, filing)
                run.log("extractions", record)
            print(f"{filing.metadata.accession} {key} {record.issue or 'extracted'}")


def review_evidence(run: Run, args) -> None:
    require_complete(run, "extract")
    records, _ = load_evidence(run)
    record = records.get(args.key)
    if record is None:
        raise ValueError("Extraction key is absent from this run")
    if record.issue and args.verdict == "approved":
        raise ValueError(f"This extraction failed automatic verification: {record.issue}")
    if not args.note.strip():
        raise ValueError("Record a review note that explains the verdict")
    review = Review(key=args.key, verdict=args.verdict, note=args.note, reviewed_at=now())
    run.log("reviews", review)
    print(f"{args.verdict} {args.key}")


def check_replay(original: Run, replay: Run, metrics: dict) -> None:
    if metrics != original.read("metrics"):
        raise ValueError("Offline replay produced different metrics")
    for name in ("decisions", "fills", "outcomes"):
        left, right = original.log_records(name), replay.log_records(name)
        for records in (left, right):
            for record in records:
                record.pop("run_id", None)
                record["decision_id"] = record["decision_id"].split(":", 1)[1]
        if left != right:
            raise ValueError(f"Offline replay produced different {name}")


def score(run: Run, args, settings, config: bytes) -> None:
    replay = args.command == "replay"
    baseline = args.command == "baseline"
    source = None
    evidence_hashes = None
    if baseline:
        phase = args.phase
        hashes = archive_inputs(settings, config, run.inputs)
    else:
        source = Run.named(settings.paths.runs, args.source_run)
        modes = ("evaluate", "baseline") if replay else ("extract",)
        source_manifest = require_complete(source, *modes)
        if replay and runtime() != source_manifest["runtime"]:
            raise ValueError("Restore the Python, dependencies, and source revision from the evaluation manifest")
        baseline = source_manifest["mode"] == "baseline"
        phase = source_manifest["phase"]
        hashes = source_manifest["inputs_sha256"]
        run.copy_inputs(source, hashes)
        if not baseline:
            expected = source_manifest["evidence_sha256"] if replay else None
            evidence_hashes = run.copy_evidence(source, expected)
    settings, snapshots, rebalances, extractor, provenance = prepare(run, phase, hashes)
    manifest(
        run,
        args.command,
        phase,
        hashes,
        source_run=source.id if source else None,
        evidence_sha256=evidence_hashes,
        **provenance,
    )
    records, reviews = ({}, {}) if baseline else load_evidence(run)

    def lookup(snapshot):
        if snapshot.filing_age_days is not None and snapshot.filing_age_days > settings.strategy.max_filing_age_days:
            return EventResult(issue="filing_stale")
        return extractor.from_saved(snapshot, records, reviews)

    metrics = evaluate(run.id, settings, snapshots, rebalances, None if baseline else lookup, run.log)
    if replay:
        check_replay(source, run, metrics)
    run.write("metrics", metrics)
    print(json.dumps(metrics, indent=2))


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", type=Path, default=Path("config/example.toml"))
    commands = cli.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract", help="Archive the inputs and collect eligible exhibit analyses")
    extract.add_argument("--run-id", required=True)
    extract.add_argument("--phase", choices=("development", "test"), required=True)
    extract.add_argument("--reuse-evidence", metavar="EXTRACTION_RUN")

    review = commands.add_parser("review", help="Record a verdict after reading the exhibit and model analysis")
    review.add_argument("--run-id", required=True)
    review.add_argument("--key", required=True)
    review.add_argument("--verdict", choices=("approved", "rejected"), required=True)
    review.add_argument("--note", required=True)

    baseline = commands.add_parser("baseline", help="Score only the price policy without model access")
    baseline.add_argument("--run-id", required=True)
    baseline.add_argument("--phase", choices=("development", "test"), required=True)

    for command, help_text in (
        ("evaluate", "Score using the archived inputs and reviews from an extraction run"),
        ("replay", "Reproduce a completed comparison or baseline offline"),
    ):
        scoring = commands.add_parser(command, help=help_text)
        scoring.add_argument("--run-id", required=True)
        scoring.add_argument("--source-run", required=True)
    return cli


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    run = None
    created = False
    try:
        config = args.config.read_bytes()
        settings = load_settings(args.config, config)
        run = Run.named(settings.paths.runs, args.run_id)
        if args.command == "review":
            review_evidence(run, args)
            return 0
        run.create()
        created = True
        if args.command == "extract":
            extract_phase(run, args, settings, config)
        else:
            score(run, args, settings, config)
        run.status("complete")
    except (OSError, ValueError, KeyError, SchemaError) as exc:
        if created:
            try:
                run.status("paused" if isinstance(exc, MissingOpen) else "failed", str(exc))
            except OSError as status_error:
                print(f"Could not record run status: {status_error}", file=sys.stderr)
        print(f"stocklab: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
