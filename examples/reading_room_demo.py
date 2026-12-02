"""Publish the bundled Apache-2.0 reading-room corpus through the installed ATLAS CLI."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, help="Workspace from atlas session")
    parser.add_argument("--collection", required=True, help="Collection in that workspace")
    args = parser.parse_args()
    dataset = Path(__file__).resolve().parents[1] / "benchmarks" / "reading-room-v1"
    manifest = json.loads((dataset / "manifest.json").read_bytes())
    raw = (dataset / "corpus.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["sha256"]["corpus.json"]:
        parser.exit(1, "The reading-room corpus differs from its manifest.\n")
    corpus = json.loads(raw)
    target = ["--workspace", args.workspace, "--collection", args.collection]
    cli = [sys.executable, "-m", "atlas_knowledge.cli"]
    # One local file is reused. Source keys stay in the CLI argument, outside the filesystem path.
    with tempfile.TemporaryDirectory() as directory:
        text_file = Path(directory) / "document.txt"
        for source_key, record in sorted(corpus.items()):
            text_file.write_bytes(record["text"].encode("utf-8"))
            result = subprocess.run(
                [*cli, "ingest", str(text_file), *target, "--source", source_key]
            )
            if result.returncode:
                raise SystemExit(result.returncode)
    raise SystemExit(subprocess.run([*cli, "search", "binder", *target]).returncode)


if __name__ == "__main__":
    main()
