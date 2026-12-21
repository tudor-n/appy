"""Screenshots (jv4.6.3): one list of every screenshot Tudor might want (his own folder, what Appy
looked at, whiteboard photos, pages back from the Lab Hub's smartboard), the overlay's screenshots
panel, and sending any of them to the smartboard or the tablet when he asks.

`library.py` (the sources, ids, thumbnails, board copies, the sent log and the board's strip),
`thumbs.py` (fitted copies), `smartboard.py` (pushes the board acknowledges), `send.py` (one send
for voice, click+voice and a drag), `panel.py` (the overlay card's state), `voice.py` ("open my
screenshots", "close the screenshots"). `build()` wires it into Appy (APPY_SCREENSHOTS=0 turns it
off); `Screenshots.attach_hub` into the Lab Hub. Tudor's screenshot folder is read only."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from screenshots.library import BOARD_DIR, CACHE, MINE_DIR, Library
from screenshots.panel import Panel
from screenshots.send import Sender

# The self-started lines (source "tablet"): a page came back from the board, the board was full
GOT_PAGE_TURN = ("[tablet] A page from the Lab Hub's smartboard just came back to the workstation; "
                 "it's at the top of his screenshots panel. Tell him in one short line, e.g. \"Got the "
                 "smartboard.\" No greeting.")
BOARD_FULL_TURN = ("[tablet] The Lab Hub's smartboard is full of pictures (30, or 150 MB) and refused "
                   "the one just sent to it. Tell him in one short line, e.g. \"The smartboard is full: "
                   "clear some pictures first.\" No greeting.")
STRIP_EVERY_S = 5.0


class Screenshots:
    def __init__(self, library: Library, panel: Panel, sender: Sender, cache: Path,
                 say: Callable[[str], None] | None = None):
        self.library, self.panel, self.sender, self.cache = library, panel, sender, Path(cache)
        self.say = say
        self.smartboard = None  # attach_hub makes it: the Lab Hub is its way to the board

    def start(self) -> None:
        self.library.start()

    def stop(self) -> None:
        self.panel.closed()
        self.library.stop()

    def _say(self, text: str) -> None:
        if self.say is None:
            return
        try:
            self.say(text)
        except Exception as exc:
            print(f"[screenshots] say failed: {type(exc).__name__}: {exc}")

    def _on_page(self, item: dict) -> None:
        self._say(GOT_PAGE_TURN)
        self.panel.refresh()

    def send_dropped(self, item_id: str, to: str) -> None:
        """A thumbnail dropped on a target in the panel: sent off the WebSocket's loop (a board
        copy takes a moment), then the card is told how it went. Only one the open panel lists:
        the overlay queues its messages while its socket is down and sends them on reconnect, so
        a drop that already showed "Appy didn't answer" must not be carried out minutes later."""
        if not self.panel.lists(item_id):
            self.panel.sent(item_id, to, "The panel was closed or changed: nothing was sent.")
            return

        def run():
            try:
                result = self.sender.send(item_id, to)
            except Exception as exc:
                result = {"error": f"{type(exc).__name__}: {exc}"}
            self.panel.sent(item_id, to, result.get("error"))
        threading.Thread(target=run, daemon=True, name="screenshot-send").start()

    def attach_hub(self, hub) -> None:
        """The smartboard, through the Lab Hub: its feed tells the board of a push (and repeats
        the pending ones in every reset), its server serves the pictures and takes pages back,
        and its `pictures` card is the board's strip."""
        from screenshots.smartboard import Smartboard
        feed = getattr(hub, "feed", None)
        board = Smartboard(self.cache / "pending.json", self.library,
                           feed_push=feed.push if feed is not None else None)
        board.on_full = lambda: self._say(BOARD_FULL_TURN)
        self.library.keep_board = board.copy_names
        self.smartboard = self.sender.smartboard = board
        hub.library, hub.smartboard, hub.on_page = self.library, board, self._on_page
        if feed is not None:
            feed.board_replay = board.pending
        hub.add_source("pictures", lambda: {"items": self.library.board_strip()}, STRIP_EVERY_S)


def build(env, *, ui, tablet=None, say: Callable[[str], None] | None = None,
          cache: Path = CACHE) -> Screenshots | None:
    """The library, the panel and the sender, with the overlay's clicks wired to them; None with
    APPY_SCREENSHOTS=0. `say(text)` queues a self-started line (main.py: only when he's in the
    room and not in focus)."""
    if env.get("APPY_SCREENSHOTS", "1").strip() == "0":
        print("[screenshots] off (APPY_SCREENSHOTS=0)")
        return None
    mine = Path(env.get("APPY_SCREENSHOTS_DIR", "").strip() or MINE_DIR).expanduser()
    boards = Path(env.get("APPY_SMARTBOARD_DIR", "").strip() or BOARD_DIR).expanduser()
    library = Library(mine, boards, cache, store=getattr(tablet, "store", None))
    panel = Panel(ui, library)
    library.on_change = panel.refresh
    shots = Screenshots(library, panel, Sender(library, tablet=tablet), cache, say=say)
    ui.on_screenshot_select = panel.select
    ui.on_screenshot_send = shots.send_dropped
    ui.on_screenshots_closed = panel.closed
    return shots
