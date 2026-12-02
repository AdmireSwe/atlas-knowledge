"""Start the installed wheel and exercise its public endpoint over HTTP."""

import json
import socket
import subprocess
import sys
from importlib.resources import files
from urllib.request import urlopen

from atlas_knowledge.domain.documents import IngestSource
from atlas_knowledge.infrastructure.parsing import get_parser
from atlas_knowledge.infrastructure.storage.migrate import MIGRATIONS


def check_packaged_ingestion() -> None:
    storage = files("atlas_knowledge.infrastructure.storage")
    for migration in MIGRATIONS:
        assert storage.joinpath(migration).is_file()
    source = IngestSource("local", "manuals", "smoke", "text/plain", b"Package check.")
    sections = get_parser(source.media_type).parse(source)
    assert [section.text for section in sections] == ["Package check."]
    print("Installed wheel includes the migration and runs its isolated parser.")


def main() -> None:
    check_packaged_ingestion()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        # Hand off an already-listening socket so concurrent checks cannot race for a port.
        args = [sys.executable, "-I", "-m", "uvicorn", "atlas_knowledge.api:app"]
        server = subprocess.Popen(
            [*args, "--fd", str(listener.fileno())], pass_fds=(listener.fileno(),)
        )
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=10) as response:
                assert response.status == 200 and json.load(response) == {"status": "ok"}
            print("Installed wheel served the versioned health endpoint.")
            with urlopen(f"http://127.0.0.1:{port}/api/v1/benchmarks/field-manual-v1/summary") as r:
                assert r.status == 200 and json.load(r)["dataset"] == "field-manual"
            print("Installed wheel served the public benchmark without workspace credentials.")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
