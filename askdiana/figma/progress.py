"""A status line that keeps moving while the import waits on Figma, the AI or TypeScript."""

import sys
import threading
import time


def duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    if seconds < 86400:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
    return f"{seconds // 86400}d {seconds % 86400 // 3600}h"


class Status:
    """``with Status("AI is writing") as s:`` repaints one line; ``s.received(n)`` adds the characters so far.

    Prints nothing when the output isn't a terminal. ASCII only, for the Windows console.
    """

    def __init__(self, label: str, stream=None):
        self.label = label
        self.stream = stream or sys.stdout
        self.chars = 0
        self._started = time.monotonic()
        self._done = threading.Event()
        self._thread = None
        self._width = 0

    def received(self, chars: int) -> None:
        self.chars = chars

    def line(self) -> str:
        text = f"        {self.label}  {duration(time.monotonic() - self._started)}"
        if self.chars:
            text += f"  {self.chars:,} characters"
        return text

    def __enter__(self):
        if self.stream.isatty():
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._done.set()
        if self._thread:
            self._thread.join()
            self._paint("")
            self.stream.write("\r")
            self.stream.flush()
        return False

    def _run(self) -> None:
        while not self._done.is_set():
            self._paint(self.line())
            self._done.wait(0.5)

    def _paint(self, text: str) -> None:
        self.stream.write("\r" + text.ljust(self._width))
        self.stream.flush()
        self._width = len(text)
