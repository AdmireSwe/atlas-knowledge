"""Private, origin-bound credentials for the atlas command."""

import argparse
import json
import math
import os
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class UsageError(Exception):
    """Safe, locally authored input guidance for display in a terminal."""


@dataclass(frozen=True)
class Configuration:
    path: Path
    api_url: str
    token: str = field(repr=False)
    timeout: float


def _private_bytes(path: Path, limit: int) -> bytes:
    # Validate the opened inode before reading. Nonblocking open avoids waiting on special files.
    if os.name != "posix":
        raise UsageError(
            "Private files require POSIX permissions. Supply the token via stdin or environment."
        )
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & ~0o600
        ):
            raise UsageError("Use a regular file owned by you with permissions 0600 or stricter.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise UsageError("The credential or configuration file exceeds its byte limit.")
    return data


def _load(path: Path) -> dict[str, object]:
    if os.name != "posix" and not path.exists():
        return {}
    try:
        raw = _private_bytes(path, 16384)
    except FileNotFoundError:
        return {}
    except OSError:
        raise UsageError("Could not securely open the CLI configuration file.") from None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise UsageError("The CLI configuration must be a valid JSON object.") from None
    if not isinstance(data, dict) or set(data) != {"api_url", "token", "timeout"}:
        raise UsageError("The configuration must contain api_url, token and timeout.")
    return data


def _read_token(path: Path | None, stdin: bool) -> str:
    try:
        if stdin:
            if sys.stdin.isatty():
                raise UsageError("Pipe a token to standard input to keep it off the terminal.")
            raw = sys.stdin.buffer.read(1027)
        else:
            assert path is not None
            raw = _private_bytes(path, 1026)
        return raw.decode("ascii").removesuffix("\n").removesuffix("\r")
    except (OSError, UnicodeError):
        raise UsageError("Could not read the private ASCII token file or stream.") from None


def configuration(args: argparse.Namespace) -> Configuration:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = Path(args.config or os.environ.get("ATLAS_CONFIG") or base / "atlas" / "config.json")
    saved = _load(path)
    url = (
        args.api_url
        if args.api_url is not None
        else os.environ.get("ATLAS_API_URL", saved.get("api_url", "http://127.0.0.1:8090"))
    )
    timeout = (
        args.timeout
        if args.timeout is not None
        else os.environ.get("ATLAS_TIMEOUT", saved.get("timeout", 60))
    )
    if not isinstance(url, str) or not url:
        raise UsageError("Supply the service origin with --api-url.")
    if isinstance(timeout, bool) or not isinstance(timeout, (str, float, int)):
        raise UsageError("Set the timeout to a number greater than zero and at most 120 seconds.")
    try:
        seconds = float(timeout)
    except (ValueError, OverflowError):
        raise UsageError(
            "Set the timeout to a number greater than zero and at most 120 seconds."
        ) from None
    if not math.isfinite(seconds) or not 0 < seconds <= 120:
        raise UsageError("Set the timeout to a number greater than zero and at most 120 seconds.")

    if args.token_file is not None or args.token_stdin:
        token: object = _read_token(args.token_file, args.token_stdin)
    elif "ATLAS_TOKEN" in os.environ and "ATLAS_TOKEN_FILE" in os.environ:
        raise UsageError("Choose only one of ATLAS_TOKEN or ATLAS_TOKEN_FILE.")
    elif "ATLAS_TOKEN_FILE" in os.environ:
        token = _read_token(Path(os.environ["ATLAS_TOKEN_FILE"]), False)
    elif "ATLAS_TOKEN" in os.environ:
        token = os.environ["ATLAS_TOKEN"]
    else:
        if saved and url.rstrip("/") != str(saved.get("api_url")).rstrip("/"):
            raise UsageError("Supply a credential explicitly when changing the saved API origin.")
        token = saved.get("token")
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 1024
        or not token.isascii()
        or any(ord(char) < 33 or ord(char) > 126 for char in token)
    ):
        raise UsageError("Supply a single visible ASCII bearer token of 1–1024 characters.")
    return Configuration(path, url, token, seconds)


def save(config: Configuration) -> None:
    if os.name != "posix":
        raise UsageError("Saving credentials requires POSIX file permissions.")
    parent = config.path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise UsageError(
                "Save the configuration in a directory you own without shared write access."
            )
        fd, temp = tempfile.mkstemp(prefix=".atlas-", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(
                    {"api_url": config.api_url, "token": config.token, "timeout": config.timeout},
                    file,
                )
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, config.path)
        finally:
            Path(temp).unlink(missing_ok=True)
    except OSError:
        raise UsageError("Could not securely save the CLI configuration.") from None
