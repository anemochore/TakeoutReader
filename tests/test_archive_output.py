"""Integration coverage for rich mail, shared attachment paths, and progress."""

import json
import re
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import unquote

import pytest

from takeoutreader.core.parser import parse_eml_folder, parse_mbox, parse_multi_sources
from takeoutreader.core.renderer import generate_output
from takeoutreader.core.validator import validate_output


def read_js(path: Path, prefix: str):
    script = path.read_text(encoding="utf-8").strip()
    assert script.startswith(prefix) and script.endswith(";")
    return json.loads(script[len(prefix):-1])


def test_rich_archive_keeps_search_text_and_local_attachments(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    payload = b"image payload" * 200
    rich = EmailMessage()
    rich["Message-ID"] = "<rich@example.invalid>"
    rich.set_content("Separate search text")
    rich.add_alternative(
        '<table><tr><td style="background:#eef">Cell</td></tr></table>'
        '<a href="https://example.invalid">Link</a>'
        '<img src="cid:logo@example.invalid">'
        '<img src="https://example.invalid/banner.png">'
        '<script>void 0</script>',
        subtype="html",
    )
    rich.get_payload()[-1].add_related(
        payload, maintype="image", subtype="png", cid="<logo@example.invalid>",
    )
    (source / "01.eml").write_bytes(rich.as_bytes())

    plain = EmailMessage()
    plain["Message-ID"] = "<plain@example.invalid>"
    plain.set_content("Plain message")
    plain.add_attachment(payload, maintype="image", subtype="png", filename="copy.png")
    (source / "02.eml").write_bytes(plain.as_bytes())

    mails, _ = parse_eml_folder(str(source))
    archive = tmp_path / "archive"
    _, index = generate_output(mails, str(archive))
    records = read_js(archive / "mails.js", "var D=")
    bodies = read_js(archive / "bodies.js", "var B=")
    rich_index = next(i for i, record in enumerate(records) if "bodyHtml" in record)
    plain_index = 1 - rich_index
    rich_record, plain_record = records[rich_index], records[plain_index]
    assert "bodyHtml" not in plain_record
    assert bodies[rich_index].strip() == "Separate search text"
    assert bodies[plain_index].strip() == "Plain message"

    attachment_url, = rich_record["pjp"]
    assert plain_record["pjp"] == [attachment_url]
    attachment = archive / unquote(attachment_url)
    assert attachment.parent == archive / "pj"
    assert attachment.name == f"{rich_index:06d}__pj_sans_nom.png"
    assert attachment.read_bytes() == payload
    assert list((archive / "pj").iterdir()) == [attachment]

    body_html = (archive / rich_record["bodyHtml"]).read_text(encoding="utf-8")
    assert '<td style="background:#eef">Cell</td>' in body_html
    assert '<a href="https://example.invalid"' in body_html
    assert f'src="../{attachment_url}"' in body_html
    assert "banner.png" not in body_html
    assert "<script" not in body_html
    assert "default-src 'none'" in body_html
    index_html = Path(index).read_text(encoding="utf-8")
    assert 'sandbox="allow-popups allow-same-origin"' in index_html
    assert "data-body-src" in index_html
    assert validate_output(str(archive), 2)[1] == 0


def test_conversion_reports_each_five_percent_once(tmp_path, capsys):
    mbox = tmp_path / "source.mbox"
    with mbox.open("wb") as out:
        for i in range(101):
            msg = EmailMessage()
            msg["Message-ID"] = f"<{i}@example.invalid>"
            msg.set_content("Sample")
            msg.add_attachment(b"x" * 2048, maintype="application", subtype="pdf", filename="sample.pdf")
            out.write(b"From sender@example.invalid Mon Nov 30 00:00:00 2026\n")
            out.write(msg.as_bytes() + b"\n")
    mails, _ = parse_mbox(str(mbox))
    generate_output(mails, str(tmp_path / "archive"))
    output = capsys.readouterr().out
    percentages = re.findall(r"\[INDEX\] index \d+ mails \((\d+)%\)", output)
    assert list(map(int, percentages)) == list(range(0, 101, 5))
    assert "[INDEX] index 101 mails (100%)" in output
    assert "[INDEX] attachment-index" not in output
    for stage in ("parse", "attachments", "archive"):
        percentages = re.findall(rf"\[PROGRESS\] {stage} \d+/101 \((\d+)%\)", output)
        assert list(map(int, percentages)) == list(range(5, 101, 5))
        assert f"[PROGRESS] {stage} 101/101 (100%)" in output


def test_mbox_attachment_reads_use_saved_offsets_in_file_order(tmp_path, monkeypatch):
    from takeoutreader.core.extractor import extract_pj_to_disk
    from takeoutreader.core.mbox_index import ProgressMbox

    source = tmp_path / "sample.mbox"
    with source.open("wb") as out:
        for index in range(5):
            msg = EmailMessage()
            msg["Date"] = f"0{index + 1} Jan 2020 00:00:00 +0000"
            msg["Message-ID"] = f"<{index}@example.invalid>"
            msg.set_content("Message")
            if index in (1, 4):
                msg.add_attachment(
                    bytes([index]) * 2048, maintype="application", subtype="pdf",
                    filename="sample.pdf",
                )
            out.write(b"From sender@example.invalid Wed Jan 1 00:00:00 2020\n")
            out.write(msg.as_bytes() + b"\n")
    mails, _ = parse_mbox(str(source))
    selected = [mail for mail in mails if mail["p"]]
    assert len(selected) == 2
    assert "_mbox_span" not in next(mail for mail in mails if not mail["p"])

    visits = []
    original_get_file = ProgressMbox.get_file

    def reject_reindex(self):
        raise AssertionError("Attachment extraction must not index the mailbox again")

    def track_reads(self, key, from_=False):
        visits.append(self.message_span(key))
        return original_get_file(self, key, from_=from_)

    monkeypatch.setattr(ProgressMbox, "_generate_toc", reject_reindex)
    monkeypatch.setattr(ProgressMbox, "get_file", track_reads)

    archive = tmp_path / "archive"
    assert extract_pj_to_disk(mails, str(archive)) == (2, 4096)
    assert visits == sorted(mail["_mbox_span"] for mail in selected)
    for i, mail in enumerate(mails):
        if mail["p"]:
            index = int(mail["_mid"][1])
            path, = mail["pjp"]
            assert path == f"pj/{i:06d}__sample.pdf"
            assert (archive / path).read_bytes() == bytes([index]) * 2048


@pytest.mark.parametrize("first_format", ["mbox", "eml"])
def test_cross_source_labels_follow_message_id_after_sorting(tmp_path, first_format):
    first = tmp_path / ("first.mbox" if first_format == "mbox" else "eml")
    second = tmp_path / "second.mbox"

    def message(mid, day, label):
        msg = EmailMessage()
        msg["Message-ID"] = f"<{mid}@example.invalid>"
        msg["Date"] = f"{day} Jan 2020 00:00:00 +0000"
        msg["X-Gmail-Labels"] = label
        msg.set_content(mid)
        return msg.as_bytes()

    def write_mbox(path, *messages):
        with path.open("wb") as stream:
            for msg in messages:
                stream.write(b"From sender@example.invalid Wed Jan 1 00:00:00 2020\n")
                stream.write(msg + b"\n")

    older = message("older", "01", "Older")
    newer = message("newer", "02", "Newer")
    if first_format == "mbox":
        write_mbox(first, older, newer)
    else:
        first.mkdir()
        (first / "01.eml").write_bytes(older)
        (first / "02.eml").write_bytes(newer)
    write_mbox(second, message("older", "01", "Merged"))

    mails = parse_multi_sources([str(first), str(second)])
    assert [mail["_mid"] for mail in mails] == ["<newer@example.invalid>", "<older@example.invalid>"]
    assert [mail["labels"] for mail in mails] == [["Newer"], ["Older", "Merged"]]
