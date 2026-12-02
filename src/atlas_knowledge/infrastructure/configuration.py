"""Bounded reads of operator-managed JSON configuration at request boundaries."""

import os
import stat


def read_configuration(path: str, max_bytes: int = 65536) -> bytes:
    def open_nonblocking(filename: str, flags: int) -> int:
        return os.open(filename, flags | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=open_nonblocking) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Configuration must be a regular file.")
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Configuration exceeds its byte limit.")
    return data
