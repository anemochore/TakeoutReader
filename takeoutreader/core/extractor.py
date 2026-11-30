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
from email import policy
from email.parser import BytesParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import quote

from takeoutreader.core.constants import MIN_PJ_SIZE, SKIP_MIME, EXT_MAP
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


def _extract_pj_from_message(msg: mailbox.mboxMessage) -> list[tuple[str, bytes]]:
    """Extract binary attachments from a single message.

    Returns:
        List of (filename, raw_bytes) tuples.
    """
    pj_files: list[tuple[str, bytes]] = []
    if not msg.is_multipart():
        return pj_files

    for part in msg.walk():
        ct = part.get_content_type()
        if ct in SKIP_MIME:
            continue

        filename = part.get_filename()
        if not filename:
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

        pj_files.append((name, payload))

    return pj_files


class AttachmentStore:
    """Keep shared attachments in the folder of the first mail that supplies them."""

    def __init__(self, output_dir: str) -> None:
        self.directory = Path(output_dir) / "pj"
        self.paths: dict[str, str] = {}

    def save(self, mail_idx: int, name: str, data: bytes) -> tuple[str, int]:
        digest = hashlib.sha256(data).hexdigest()
        if digest in self.paths:
            return self.paths[digest], 0

        mail_directory = self.directory / f"{mail_idx:05d}"
        mail_directory.mkdir(parents=True, exist_ok=True)
        filename = mail_directory / name
        stem, extension = filename.stem, filename.suffix
        counter = 1
        while filename.exists():
            with filename.open("rb") as existing:
                if existing.read(len(data) + 1) == data:
                    relative_path = f"pj/{mail_directory.name}/{quote(filename.name)}"
                    self.paths[digest] = relative_path
                    return relative_path, 0
            filename = mail_directory / f"{stem}_{counter:02d}{extension}"
            counter += 1

        # Publish only complete files, so a failed write cannot poison a retry.
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=mail_directory, delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(data)
            temporary_path.replace(filename)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        relative_path = f"pj/{mail_directory.name}/{quote(filename.name)}"
        self.paths[digest] = relative_path
        return relative_path, len(data)


def extract_pj_to_disk(
    mails: list[MailDict], output_dir: str,
) -> tuple[int, int]:
    """Extract attachments to output_dir/pj/, deduplicated by content.

    Updates each mail's ``pjp`` field with relative paths to the extracted
    files. Handles both .eml and .mbox sources — .mbox requires a second
    pass through the file since we can't keep all payloads in memory.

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

    # Split by source type — .eml can be read individually, .mbox needs
    # a full re-read (grouped by file to avoid reading the same mbox N times)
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

    # --- .eml files: read each one individually ---
    for idx_done, (mail_idx, m) in enumerate(eml_mails):
        if (idx_done + 1) % 500 == 0:
            elapsed = time.time() - start
            print(f"    ... {idx_done+1:,}/{len(eml_mails):,} eml | "
                  f"{nb_extracted:,} files | {elapsed:.0f}s", flush=True)

        try:
            with open(m["_src"], "rb") as f:
                msg = parser.parsebytes(f.read())

            pj_files = _extract_pj_from_message(msg)
            pjp: list[str] = []

            for name, data in pj_files:
                rel_path, sz = store.save(mail_idx, name, data)
                pjp.append(rel_path)
                nb_extracted += 1
                nb_written += int(sz > 0)
                total_bytes += sz

            m["pjp"] = pjp

        except Exception as e:
            erreurs += 1
            if erreurs <= 10:
                log.warning("Attachment extraction error: %s", e)
                print(f"    [!] PJ error: {e}")

    # --- .mbox files: re-read and match by Message-ID ---
    for mbox_path, mail_list in mbox_groups.items():
        if not os.path.isfile(mbox_path):
            continue

        mid_to_mail: dict[str, tuple[int, MailDict]] = {}
        for mail_idx, m in mail_list:
            mid = m.get("_mid", "")
            if mid:
                mid_to_mail[mid] = (mail_idx, m)

        if not mid_to_mail:
            continue

        print(f"    [PJ/MBOX] Re-reading {os.path.basename(mbox_path)} "
              f"for {len(mid_to_mail):,} mails...", flush=True)

        mbox = mailbox.mbox(mbox_path, factory=lambda f: parser.parse(f))
        found = 0

        for message in mbox:
            if not mid_to_mail:
                break  # found everything we need, stop early

            raw_id = message.get("Message-ID")
            msg_id = str(raw_id).strip() if raw_id else ""

            if msg_id not in mid_to_mail:
                continue

            mail_idx, m = mid_to_mail.pop(msg_id)
            found += 1

            try:
                pj_files = _extract_pj_from_message(message)
                pjp = []

                for name, data in pj_files:
                    rel_path, sz = store.save(mail_idx, name, data)
                    pjp.append(rel_path)
                    nb_extracted += 1
                    nb_written += int(sz > 0)
                    total_bytes += sz

                m["pjp"] = pjp

            except Exception as e:
                erreurs += 1

        print(f"    [PJ/MBOX] {found:,} mails matched, attachments extracted")

    elapsed = time.time() - start
    print(f"  [PJ] {nb_extracted:,} attachment links, {nb_written:,} files written "
          f"({total_bytes / (1024**2):.1f} MB) in {elapsed:.0f}s"
          + (f", {erreurs} errors" if erreurs else ""))

    return nb_extracted, total_bytes
