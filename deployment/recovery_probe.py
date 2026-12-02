"""Verify a real publication's identity, history and search results over proxied HTTP."""

import hashlib
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DOCUMENT = "/api/v1/workspaces/example/collections/manuals/documents/field-guide"
SEARCH = "/api/v1/workspaces/example/search"
OLD = "The original auroral compass calibration uses amber."
NEW = "The revised auroral compass calibration uses quartz."


def main(url: str, state: Path, evidence: Path, action: str) -> None:
    token = (state / "bootstrap.token").read_text().strip()

    def request(
        path: str,
        method: str = "GET",
        data: bytes | None = None,
        media: str = "text/plain",
        status: int = 200,
    ) -> dict:
        req = Request(
            url + path,
            method=method,
            data=data,
            headers={"Authorization": "Bearer " + token, "Content-Type": media},
        )
        try:
            with urlopen(req, timeout=15) as result:
                assert result.status == status
                return json.load(result)
        except HTTPError as error:
            if error.code == status:
                return {}
            raise AssertionError(
                f"{method} returned HTTP {error.code}, expected {status}"
            ) from None

    with urlopen(url + "/", timeout=15) as result:
        assert b'<div id="root">' in result.read()
    assert request("/api/v1/health") == {"status": "ok"}
    request("/api/v1/ready")
    if action == "seed":
        request(DOCUMENT, "PUT", OLD.encode())
        request(DOCUMENT + "?expected_revision=1", "PUT", NEW.encode())
    elif action == "after_backup":
        request(DOCUMENT + "-later", "PUT", b"Written only after backup.")
        return
    elif action == "restored":
        request(DOCUMENT + "-later", status=404)
    elif action != "restarted":
        raise ValueError("Unknown action")
    snapshots = []
    for path, content, revision in ((DOCUMENT, NEW, 2), (DOCUMENT + "/revisions/1", OLD, 1)):
        result = request(path)
        assert result["revision"] == revision
        assert result["sections"][0]["text"] == content
        assert result["digest"] == hashlib.sha256(content.encode()).hexdigest()
        snapshots.append([result[key] for key in ("document_id", "version_id", "digest")])
    search = request(
        SEARCH,
        "POST",
        json.dumps(
            {
                "query": "quartz",
                "strategy": "lexical",
                "collections": ["manuals"],
            }
        ).encode(),
        "application/json",
    )
    (hit,) = search["hits"]
    assert hit["text"] == NEW and hit["source_key"] == "field-guide"
    assert [hit[k] for k in ("document_id", "version_id", "digest")] == snapshots[0]
    request(DOCUMENT.replace("/example/", "/other/"), status=403)
    if action == "seed":
        evidence.write_text(json.dumps(snapshots))
    else:
        assert snapshots == json.loads(evidence.read_text())
    print(
        f"{action}: matched active and historical identity, authorised lexical hit, denied scope."
    )


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
