"""Conversion progress messages shared by CLI and GUI."""

import re

INDEX_PROGRESS_LINE = re.compile(r"\[INDEX\] (index|attachment-index) (\d+) mails \((\d+)%\)")
PROGRESS_LINE = re.compile(r"\[PROGRESS\] (parse|attachments|archive) (\d+)/(\d+) \((\d+)%\)")


class Progress:
    """Report each 5% boundary at most once during a phase."""

    def __init__(self, stage: str, total: int) -> None:
        self.stage = stage
        self.total = total
        self.last_percent = -5

    def update(self, completed: int, *, discovered: int | None = None) -> None:
        percent = min(100, 100 * completed // self.total) if self.total else 100
        percent -= percent % 5
        if percent <= self.last_percent or (discovered is None and not percent):
            return
        self.last_percent = percent
        if discovered is None:
            print(f"  [PROGRESS] {self.stage} {completed}/{self.total} ({percent}%)", flush=True)
        else:
            print(f"  [INDEX] {self.stage} {discovered} mails ({percent}%)", flush=True)
