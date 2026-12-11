"""The bytes of an upload: a bytes-like value or a seekable binary file, read in chunks."""

from __future__ import annotations

import asyncio
import io
import os
from collections.abc import AsyncIterator
from typing import BinaryIO

CHUNK_BYTES = 1024 * 1024
UploadData = bytes | bytearray | memoryview | BinaryIO


class Payload:
    """`size` is known up front; a file is read from where it stood when the payload was made,
    and `rewind` hands it back there."""

    def __init__(self, data: UploadData) -> None:
        self._view: memoryview | None = None
        self._file: BinaryIO | None = None
        self._start = 0
        if isinstance(data, bytes | bytearray | memoryview):
            self._view = memoryview(data).cast("B")
            self.size = self._view.nbytes
            return
        if isinstance(data, io.TextIOBase):
            raise TypeError("data must be bytes or a binary file; open the file with mode 'rb'")
        if not data.seekable():
            raise TypeError("data must be bytes or a seekable binary file")
        self._file = data
        self._start = data.tell()
        self.size = data.seek(0, os.SEEK_END) - self._start
        data.seek(self._start)

    def rewind(self) -> None:
        """Put a file back where it stood when the payload was made; bytes have no position."""
        if self._file is not None:
            self._file.seek(self._start)

    def read_all(self) -> bytes:
        if self._view is not None:
            return self._view.tobytes()
        assert self._file is not None
        self._file.seek(self._start)
        content = self._file.read(self.size)
        self.rewind()
        return content

    async def chunks(self) -> AsyncIterator[bytes]:
        if self._view is not None:
            for offset in range(0, self.size, CHUNK_BYTES):
                yield self._view[offset : offset + CHUNK_BYTES].tobytes()
            return
        assert self._file is not None
        self._file.seek(self._start)
        remaining = self.size
        while remaining > 0:
            chunk = await asyncio.to_thread(self._file.read, min(CHUNK_BYTES, remaining))
            if not chunk:
                raise ValueError("the file ended before its declared size")
            remaining -= len(chunk)
            yield chunk
