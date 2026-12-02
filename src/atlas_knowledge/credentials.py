"""Issue, rotate and revoke file-backed bearer credentials on the trusted operator host."""

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import stat
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import TypeAdapter, ValidationError

from atlas_knowledge.infrastructure.configuration import read_configuration
from atlas_knowledge.presentation.access import MAX_ACCESS_FILE_BYTES, AccessFile, Credential, Grant


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_policy(path: Path, access: AccessFile) -> None:
    # Preserve implicit legacy roles until the operator explicitly migrates those credentials.
    encoded = access.model_dump_json(exclude_unset=True, indent=2).encode() + b"\n"
    if len(encoded) > MAX_ACCESS_FILE_BYTES:
        raise ValueError("Access policy exceeds the service byte limit.")
    try:
        previous = path.lstat()
        if not stat.S_ISREG(previous.st_mode):
            raise ValueError("Access policy must be a regular file.")
    except FileNotFoundError:
        previous = None
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(encoded)
            stream.flush()
            if previous is not None:
                if (
                    previous.st_mode & stat.S_IRGRP
                    and os.fstat(stream.fileno()).st_gid != previous.st_gid
                ):
                    os.fchown(stream.fileno(), -1, previous.st_gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(previous.st_mode) & 0o644)
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _change(args: argparse.Namespace) -> str:
    path: Path = args.policy
    lock_path = path.with_name(path.name + ".lock")
    if args.action != "revoke" and args.token_file.resolve() in (
        path.resolve(),
        lock_path.resolve(),
    ):
        raise ValueError("Select a separate new token file.")
    # All CLI processes coordinate on a stable inode across atomic policy replacements.
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            access = AccessFile.model_validate_json(
                read_configuration(str(path), MAX_ACCESS_FILE_BYTES)
            )
        except FileNotFoundError:
            if args.action != "issue":
                raise
            access = AccessFile(credentials=[])
        if args.action == "issue":
            grants = TypeAdapter(list[Grant]).validate_json(
                read_configuration(str(args.grants), MAX_ACCESS_FILE_BYTES)
            )
        else:
            old = next((c for c in access.credentials if c.sha256 == args.digest), None)
            if old is None:
                raise ValueError("Unknown credential digest.")
            access.credentials.remove(old)
            if args.action == "revoke":
                _write_policy(path, access)
                _sync_directory(path.parent)
                return str(args.digest)
        secret = secrets.token_urlsafe(32)
        digest = hashlib.sha256(secret.encode()).hexdigest()
        if args.action == "issue":
            # Validate the same strict JSON schema used by the running service.
            credential = Credential.model_validate_json(
                json.dumps(
                    {
                        "principal": args.principal,
                        "role": args.role,
                        "expires_at": args.expires_at,
                        "sha256": digest,
                        "grants": [g.model_dump(mode="json") for g in grants],
                    }
                )
            )
            if credential.expires_at is not None and credential.expires_at <= datetime.now(UTC):
                raise ValueError("The new credential must expire in the future.")
        else:
            assert old is not None
            credential = old.model_copy(update={"sha256": digest})
        access.credentials.append(credential)
        token_file: Path = args.token_file
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as output:
                output.write(secret + "\n")
                output.flush()
                os.fsync(output.fileno())
            _sync_directory(token_file.parent)
            _write_policy(path, access)
        except BaseException:
            token_file.unlink(missing_ok=True)
            raise
        _sync_directory(path.parent)
        return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    issue = commands.add_parser("issue", help="Create a credential from an array of grants.")
    issue.add_argument("--principal", required=True)
    issue.add_argument("--role", choices=("reader", "writer", "admin"), required=True)
    issue.add_argument("--grants", type=Path, required=True)
    issue.add_argument("--expires-at", help="Timezone-aware RFC 3339 expiry.")
    issue.add_argument("--token-file", type=Path, required=True)
    rotate = commands.add_parser("rotate", help="Replace a credential while preserving its grants.")
    rotate.add_argument("--digest", required=True)
    rotate.add_argument("--token-file", type=Path, required=True)
    revoke = commands.add_parser("revoke", help="Remove a credential from the access policy.")
    revoke.add_argument("--digest", required=True)
    try:
        print(_change(parser.parse_args()))
    except (OSError, ValueError, ValidationError):
        parser.exit(
            1, "Credential update failed. Check the policy, grants, expiry and file paths.\n"
        )


if __name__ == "__main__":
    main()
