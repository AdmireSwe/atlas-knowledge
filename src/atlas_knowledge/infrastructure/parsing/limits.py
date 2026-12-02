"""M1 parser budgets, applied to each document independently."""

from enum import IntEnum


class WorkerExit(IntEnum):
    MALFORMED = 11
    EMPTY = 12
    LIMIT = 13
    ENCRYPTED = 14


class EncryptedPdf(ValueError):
    """An encrypted PDF requires operator-side decryption before ingestion."""


MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_SECTIONS = 4096
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 2048
MAX_JSON_DEPTH = 64
MEMORY_BYTES = 384 * 1024 * 1024
CPU_SECONDS = 5
WALL_SECONDS = 10
