"""Preserve advisory and remediation information from an unfiltered Trivy JSON result."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("revision")
    parser.add_argument("scanner")
    parser.add_argument("target")
    parser.add_argument("identity")
    parser.add_argument("db_metadata", type=Path)
    args = parser.parse_args()
    raw = json.loads(args.raw.read_bytes())
    db = json.loads(args.db_metadata.read_bytes())
    if raw.get("SchemaVersion") != 2 or not raw.get("Results"):
        raise ValueError("Missing or unsupported scanner report")
    if not db.get("UpdatedAt"):
        raise ValueError("Scanner database timestamp is missing")
    observations = []
    for result in raw["Results"]:
        for item in result.get("Vulnerabilities") or ():
            observations.append(
                {
                    "component": result["Target"],
                    "type": result.get("Type"),
                    "advisory": item["VulnerabilityID"],
                    "package": item["PkgName"],
                    "installed": item["InstalledVersion"],
                    "fixed_in": item.get("FixedVersion") or None,
                    "vendor_status": item.get("Status"),
                    "severity": item["Severity"],
                    "reference": item.get("PrimaryURL"),
                }
            )
    summary = {
        "revision": args.revision,
        "target": args.target,
        "identity": args.identity,
        "scanner": args.scanner,
        "database_updated_at": db["UpdatedAt"],
        "scanned_at": raw["CreatedAt"],
        "raw_sha256": hashlib.sha256(args.raw.read_bytes()).hexdigest(),
        "counts_by_severity": dict(Counter(x["severity"] for x in observations)),
        "findings": observations,
    }
    args.output.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
