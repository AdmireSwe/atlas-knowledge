#!/usr/bin/env python3
"""Read or publish the original public demonstration note using an installed SDK."""

import argparse
import getpass
import os

from atlas_knowledge.sdk import AtlasClient, AtlasError, SearchRequest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8090")
    parser.add_argument("--workspace", default="example")
    parser.add_argument("--collection", default="manuals")
    parser.add_argument("--source", default="sdk-orientation-note")
    options = parser.parse_args()
    client = AtlasClient(
        options.api_url, os.environ.get("ATLAS_TOKEN") or getpass.getpass("ATLAS bearer: ")
    )
    text = "The orientation mark on the public reading-room map is blue."
    publication = client.ingest(
        options.workspace, options.collection, options.source, text.encode()
    )
    result = client.search(
        options.workspace, SearchRequest(collections=[options.collection], query="orientation mark")
    )
    for hit in result.hits:
        if hit.source_key == publication.source_key and hit.revision == publication.revision:
            print(f"{hit.source_key} (revision {hit.revision}, rank {hit.rank})")
            print(hit.text)
            return
    raise SystemExit("The published note was absent from the returned results.")


if __name__ == "__main__":
    try:
        main()
    except AtlasError as exc:
        raise SystemExit(str(exc)) from None
