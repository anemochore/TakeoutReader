"""Regression tests for decoding MIME bodies before data is lost."""

import base64
from email import policy
from email.parser import BytesParser

import pytest

from takeoutreader.core.parser import _extract_bodies


@pytest.mark.parametrize(
    ("declared", "actual", "text"),
    [
        ("euc-kr", "utf-8", "출근 시간과 퇴근 시간"),
        ("euc-kr", "euc-kr", "근태현황"),
        ("euc-kr", "cp949", "뷁"),
        (None, "utf-8", "채팅 메시지"),
    ],
)
def test_body_decoding_before_replacement(declared, actual, text):
    markup = f"<table><tr><td>{text}</td></tr></table>"
    content_type = "Content-Type: text/html" + (f"; charset={declared}" if declared else "")
    headers = f"{content_type}\r\nContent-Transfer-Encoding: base64\r\n\r\n"
    raw = headers.encode("ascii") + base64.b64encode(markup.encode(actual))
    plain, rich = _extract_bodies(BytesParser(policy=policy.default).parsebytes(raw))
    assert plain == f"{text} |"
    assert rich == markup
