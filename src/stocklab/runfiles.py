"""Handle immutable inputs and append-only logs for each run."""

import json
import os
import platform
import re
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from .ingestion import digest, local_path
from .settings import load_settings


EVIDENCE_LOGS = ("requests", "extractions", "reviews")
PACKAGES = (
    "numpy", "pandas", "pandas-market-calendars", "exchange-calendars", "pydantic", "httpx",
    "jsonschema", "referencing", "tzdata",
)


def now() -> datetime:
    return datetime.now(timezone.utc)


def runtime() -> dict:
    packages = {}
    for package in PACKAGES:
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    files = sorted(Path(__file__).parent.glob("*.py"))
    code = {file.name: digest(file.read_bytes()) for file in files}
    return {
        "python": platform.python_version(),
        "packages": packages,
        "package_sha256": digest(json.dumps(code, sort_keys=True).encode("utf-8")),
    }


class Run:
    def __init__(self, path: Path):
        self.path = path
        self.inputs = path / "inputs"
        self.id = path.name

    @classmethod
    def named(cls, root: Path, run_id: str):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id):
            raise ValueError("A run ID must use letters, digits, hyphens, or underscores")
        return cls(local_path(root, run_id))

    def create(self) -> None:
        self.path.mkdir(parents=True, exist_ok=False)

    def write(self, name: str, data: dict) -> None:
        content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        with (self.path / f"{name}.json").open("x", encoding="utf-8") as file:
            file.write(content + "\n")

    def read(self, name: str) -> dict:
        return json.loads((self.path / f"{name}.json").read_text(encoding="utf-8"))

    def status(self, state: str, detail: str = "") -> None:
        self.write("status", {"state": state, "detail": detail, "finished_at": now().isoformat()})

    def log(self, name: str, record: object) -> None:
        data = record.model_dump(mode="json") if isinstance(record, BaseModel) else record
        line = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
        with (self.path / f"{name}.jsonl").open("ab", buffering=0) as file:
            if file.write(line) != len(line):
                raise OSError(f"Incomplete write to {name}.jsonl")
            os.fsync(file.fileno())

    def log_bytes(self, name: str) -> bytes:
        path = self.path / f"{name}.jsonl"
        if not path.exists():
            return b""
        content = path.read_bytes()
        if content and not content.endswith(b"\n"):
            raise ValueError(f"{name}.jsonl ends with an incomplete record")
        return content

    def log_records(self, name: str) -> list:
        return [json.loads(line) for line in self.log_bytes(name).splitlines()]

    def copy_inputs(self, source, hashes: dict) -> None:
        for name, expected in hashes.items():
            source_path = local_path(source.inputs, name)
            content = source_path.read_bytes()
            if digest(content) != expected:
                raise ValueError(f"Source input hash mismatch: {name}")
            if name == "config.toml" and load_settings(source_path, content).model.api_key is not None:
                raise ValueError("Remove the API key from the archived config before copying this run")
            target = local_path(self.inputs, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

    def copy_evidence(self, source, expected: Optional[dict] = None) -> dict:
        hashes = {}
        for name in EVIDENCE_LOGS:
            content = source.log_bytes(name)
            hashes[name] = digest(content)
            if expected is not None and hashes[name] != expected[name]:
                raise ValueError(f"Source evidence hash mismatch: {name}")
            if content:
                (self.path / f"{name}.jsonl").write_bytes(content)
        return hashes
