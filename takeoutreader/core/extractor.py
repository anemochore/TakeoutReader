"""
Attachment extraction to disk.

Re-reads source files (.mbox or .eml) to pull out binary attachments
for mails that were flagged during parsing. This two-pass approach keeps
the parser fast (no disk I/O on first pass) while still extracting
everything we need.
"""

from __future__ import annotations

import hashlib
import logging
import mailbox
import os
import time
from collections import defaultdict
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import quote

from takeoutreader.core.constants import MIN_PJ_SIZE, SKIP_MIME, EXT_MAP
from takeoutreader.core.mbox_index import ProgressMbox
from takeoutreader.core.progress import Progress
from takeoutreader.core.sanitizer import decode_hdr

log = logging.getLogger(__name__)

MailDict = dict[str, Any]


def _sanitize_pj_filename(name: str) -> str:
    """Clean up an attachment filename for safe writing to disk.

    Strips characters that Windows/macOS/Linux disallow in filenames,
    and truncates absurdly long names (looking at you, Outlook).
    """
    if not name:
        return "sans_nom"
    forbidden = '<>:"/\\|?*\r\n\t'
    for c in forbidden:
        name = name.replace(c, "_")
    name = name.strip(". ")
    if len(name) > 180:
        base, ext = os.path.splitext(name)
        name = base[:175] + ext
    return name if name else "sans_nom"


def _extract_pj_from_message(msg: mailbox.mboxMessage) -> list[tuple[str, bytes, str]]:
    """Extract binary attachments from a single message.

    Returns:
        List of (filename, raw_bytes, image_content_id) tuples.
    """
    pj_files: list[tuple[str, bytes, str]] = []
    if not msg.is_multipart():
        return pj_files

    for part in msg.walk():
        ct = part.get_content_type()
        if ct in SKIP_MIME:
            continue

        filename = part.get_filename()
        cid = str(part.get("Content-ID", "")).strip().strip("<>") if ct.startswith("image/") else ""
        if not filename and not cid:
            disp = str(part.get("Content-Disposition", ""))
            if "attachment" not in disp:
                continue

        try:
            payload = part.get_payload(decode=True)
        except Exception:
            continue
        if payload is None or len(payload) < MIN_PJ_SIZE:
            continue

        if filename:
            name = _sanitize_pj_filename(decode_hdr(filename))
        else:
            ext = EXT_MAP.get(ct, ".bin")
            name = f"pj_sans_nom{ext}"

        pj_files.append((name, payload, cid))

    return pj_files


class AttachmentStore:
    """Prefix each shared filename with the first mail number that supplies it."""

    def __init__(self, output_dir: str) -> None:
        self.directory = Path(output_dir) / "pj"
        self.paths: dict[str, str] = {}

    def save(self, mail_idx: int, name: str, data: bytes) -> tuple[str, int]:
        digest = hashlib.sha256(data).hexdigest()
        if digest in self.paths:
            return self.paths[digest], 0

        self.directory.mkdir(parents=True, exist_ok=True)
        filename = self.directory / f"{mail_idx:06d}__{name}"
        stem, extension = filename.stem, filename.suffix
        counter = 1
        while filename.exists():
            with filename.open("rb") as existing:
                if existing.read(len(data) + 1) == data:
                    relative_path = f"pj/{quote(filename.name)}"
                    self.paths[digest] = relative_path
                    return relative_path, 0
            filename = self.directory / f"{stem}_{counter:02d}{extension}"
            counter += 1

        # Publish only complete files, so a failed write cannot poison a retry.
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=self.directory, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(data)
            temporary_path.replace(filename)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        relative_path = f"pj/{quote(filename.name)}"
        self.paths[digest] = relative_path
        return relative_path, len(data)


def extract_pj_to_disk(
    mails: list[MailDict], output_dir: str,
) -> tuple[int, int]:
    """Extract attachments to output_dir/pj/, deduplicated by content.

    Updates each mail's ``pjp`` field with relative paths to the extracted
    files. For .mbox sources, saved message ranges let us read just the
    messages with attachments.

    Args:
        mails: List of parsed mail dicts (modified in place).
        output_dir: Root output directory.

    Returns:
        Tuple of (attachment references, bytes written).
    """
    mails_with_pj = [
        (i, m) for i, m in enumerate(mails)
        if m.get("p", 0) > 0 and m.get("_src")
    ]

    if not mails_with_pj:
        print("    No attachments to extract")
        return 0, 0

    store = AttachmentStore(output_dir)

    print(f"  [PJ] Extracting from {len(mails_with_pj):,} mails with attachments...", flush=True)

    # Keep each source open only once while extracting its attachments.
    eml_mails = [(i, m) for i, m in mails_with_pj if m.get("_src_type") == "eml"]
    mbox_groups: dict[str, list[tuple[int, MailDict]]] = defaultdict(list)
    for i, m in mails_with_pj:
        if m.get("_src_type") == "mbox":
            mbox_groups[m["_src"]].append((i, m))

    nb_extracted = 0
    nb_written = 0
    total_bytes = 0
    erreurs = 0
    start = time.time()

    parser = BytesParser(policy=policy.default)

    def save_mail_attachments(mail_idx: int, mail: MailDict, message) -> None:
        nonlocal nb_extracted, nb_written, total_bytes
        paths = []
        images = {}
        for name, data, cid in _extract_pj_from_message(message):
            relative_path, size = store.save(mail_idx, name, data)
            paths.append(relative_path)
            if cid:
                images.setdefault(cid, relative_path)
            nb_extracted += 1
            nb_written += int(size > 0)
            total_bytes += size
        mail["pjp"] = paths
        mail["_inline_images"] = images

    # --- .eml files: read each one individually ---
    progress = Progress("attachments", len(eml_mails))
    for count, (mail_idx, m) in enumerate(eml_mails, 1):
        try:
            with open(m["_src"], "rb") as f:
                msg = parser.parsebytes(f.read())
            save_mail_attachments(mail_idx, m, msg)
        except Exception as e:
            erreurs += 1
            if erreurs <= 10:
                log.warning("Attachment extraction error: %s", e)
                print(f"    [!] PJ error: {e}")
        progress.update(count)

    # --- .mbox files: seek to recorded byte ranges in original file order ---
    for mbox_path, mail_list in mbox_groups.items():
        if not os.path.isfile(mbox_path):
            continue

        with closing(ProgressMbox(mbox_path, factory=parser.parse, index_stage="attachment-index")) as mbox:
            stamp = mbox.source_stamp()
            if all(m.get("_mbox_stamp") == stamp and "_mbox_span" in m for _, m in mail_list):
                in_file_order = sorted(mail_list, key=lambda pair: pair[1]["_mbox_span"][0])
                mbox.use_saved_spans(m["_mbox_span"] for _, m in in_file_order)
                print(f"    [PJ/MBOX] Reading {len(in_file_order):,} mails by saved offsets "
                      f"from {os.path.basename(mbox_path)}...", flush=True)
                progress = Progress("attachments", len(in_file_order))
                for key, (mail_idx, m) in enumerate(in_file_order):
                    try:
                        with mbox.get_file(key) as stream:
                            save_mail_attachments(mail_idx, m, parser.parse(stream))
                    except Exception as e:
                        erreurs += 1
                        if erreurs <= 10:
                            log.warning("Attachment extraction error: %s", e)
                    progress.update(key + 1)
                continue

            # Callers may supply older records, or the source may have changed.
            mid_to_mail = {m["_mid"]: (mail_idx, m) for mail_idx, m in mail_list if m.get("_mid")}
            if not mid_to_mail:
                continue
            print(f"    [PJ/MBOX] Re-reading {os.path.basename(mbox_path)} "
                  f"for {len(mid_to_mail):,} mails by Message-ID...", flush=True)
            found = 0
            total = len(mbox)
            progress = Progress("attachments", total)
            for count, message in enumerate(mbox, 1):
                raw_id = message.get("Message-ID")
                msg_id = str(raw_id).strip() if raw_id else ""
                if msg_id in mid_to_mail:
                    mail_idx, m = mid_to_mail.pop(msg_id)
                    found += 1
                    try:
                        save_mail_attachments(mail_idx, m, message)
                    except Exception:
                        erreurs += 1
                if not mid_to_mail:
                    progress.update(total)
                    break
                progress.update(count)

        print(f"    [PJ/MBOX] {found:,} mails matched, attachments extracted")

    elapsed = time.time() - start
    print(f"  [PJ] {nb_extracted:,} attachment links, {nb_written:,} files written "
          f"({total_bytes / (1024**2):.1f} MB) in {elapsed:.0f}s"
          + (f", {erreurs} errors" if erreurs else ""))

    return nb_extracted, total_bytes
