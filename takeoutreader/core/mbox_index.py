"""Read-only MBOX indexing with progress, using the standard mailbox reader."""

import os
from collections.abc import Iterable
from mailbox import mbox

from takeoutreader.core.progress import Progress

_CHUNK_SIZE = 4 * 1024 * 1024
_SEPARATOR = b"\nFrom "
_LINE_END = os.linesep.encode("ascii")
_BLANK_LINE = _LINE_END * 2
_OVERLAP = len(_SEPARATOR) + len(_BLANK_LINE)


class ProgressMbox(mbox):
    """Build the mailbox offset table in chunks so large attachments scan quickly."""

    def __init__(self, path, *, factory=None, index_stage="index"):
        self._index_stage = index_stage
        super().__init__(path, factory=factory, create=False)

    def source_stamp(self) -> tuple[int, int, int, int]:
        stat = os.fstat(self._file.fileno())
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def message_span(self, key: int) -> tuple[int, int]:
        return self._lookup(key)

    def use_saved_spans(self, spans: Iterable[tuple[int, int]]) -> None:
        """Limit this read-only mailbox to recorded ranges without reindexing."""
        self._toc = dict(enumerate(spans))

    def _generate_toc(self):
        # Populate the offset table used by mailbox.mbox.get_file and iterkeys.
        source = self._file
        source.seek(0)
        total = os.fstat(source.fileno()).st_size
        toc = {}
        previous_start = None
        consumed = 0
        tail = b""
        progress = Progress(self._index_stage, total)
        progress.update(0, discovered=0)

        while chunk := source.read(_CHUNK_SIZE):
            block = tail + chunk
            base = consumed - len(tail)
            if base == 0 and previous_start is None and block.startswith(b"From "):
                previous_start = 0

            # Skip separators already seen in the overlap on the previous read.
            search_at = max(0, len(tail) - len(_SEPARATOR) + 1)
            while (match := block.find(_SEPARATOR, search_at)) >= 0:
                start = match + 1
                position = base + start
                if previous_start is not None:
                    blank_before = block[max(0, start - len(_BLANK_LINE)):start] == _BLANK_LINE
                    stop = position - len(_LINE_END) if blank_before else position
                    toc[len(toc)] = (previous_start, stop)
                previous_start = position
                discovered = len(toc) + 1
                progress.update(position, discovered=discovered)
                search_at = match + len(_SEPARATOR)

            consumed += len(chunk)
            tail = block[-_OVERLAP:]
            # Report byte progress even inside a very large message.
            if consumed < total:
                progress.update(consumed, discovered=len(toc) + (previous_start is not None))

        if previous_start is not None:
            stop = consumed - len(_LINE_END) if tail.endswith(_BLANK_LINE) else consumed
            toc[len(toc)] = (previous_start, stop)
        self._toc = toc
        self._next_key = len(toc)
        self._file_length = consumed
        progress.update(consumed, discovered=len(toc))
