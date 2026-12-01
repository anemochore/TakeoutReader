"""Check chunked MBOX offsets against the standard mailbox reader."""

from contextlib import closing
from mailbox import mbox

import pytest

from takeoutreader.core import mbox_index


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"])
def test_chunked_index_matches_mailbox(tmp_path, monkeypatch, line_end):
    path = tmp_path / "sample.mbox"
    separator = b"From sender@example.invalid Mon Nov 30 00:00:00 2026"
    message = line_end.join([separator, b"Subject: Sample", b"", b"Body", b">From quoted"])
    for contents in (
        b"",
        b"preamble" + line_end,
        separator,
        message + line_end,
        message + line_end * 2,
        message + line_end * 2 + message + line_end + message + line_end * 2,
        b"preamble" + line_end + message + line_end * 2 + message,
    ):
        path.write_bytes(contents)
        with closing(mbox(path, create=False)) as standard:
            expected = [standard.get_bytes(key, from_=True) for key in standard.iterkeys()]
        for chunk_size in (1, 4, 7, 11, 32, 256):
            monkeypatch.setattr(mbox_index, "_CHUNK_SIZE", chunk_size)
            with closing(mbox_index.ProgressMbox(path)) as indexed:
                assert len(indexed) == len(expected)
                assert [indexed.get_bytes(key, from_=True) for key in indexed.iterkeys()] == expected
