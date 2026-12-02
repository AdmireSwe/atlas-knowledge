"""Create fresh operator state. The bearer secret is written once outside API mounts."""

import hashlib
import json
import secrets
import sys
from pathlib import Path


def main(directory: Path) -> None:
    if not directory.is_absolute():
        sys.exit("Specify an absolute path for new operator state.")
    directory.mkdir(mode=0o700, exist_ok=False)
    config = directory / "config"
    config.mkdir()

    def write(path: Path, value: str, mode: int = 0o444) -> None:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(value + "\n")
        path.chmod(mode)

    for name in ("db-admin", "db-api", "db-evaluator"):
        write(directory / name, secrets.token_hex(32))
    token = secrets.token_urlsafe(32)
    write(directory / "bootstrap.token", token, 0o600)
    write(
        config / "access.json",
        json.dumps(
            {
                "credentials": [
                    {
                        "principal": "bootstrap",
                        "role": "admin",
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "grants": [{"workspace_id": "example", "collection_id": "manuals"}],
                    }
                ]
            }
        ),
    )
    write(config / "endpoints.json", '{"endpoints":[]}')
    for name in ("embeddings", "generation"):
        write(config / (name + ".json"), '{"profiles":{}}')
    # Only the mounted subtree is traversable by the non-root container user.
    config.chmod(0o755)
    print("Created private operator state. Initial bearer credential is in bootstrap.token.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
