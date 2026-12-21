"""One send for every way Tudor asks (his words, a selection and his words, a drag onto a target):
a library item to the Lab Hub's smartboard or the workbench tablet. Nothing calls it on its own:
Appy's own looks never leave the workstation unless he asks."""
from __future__ import annotations

from pathlib import Path

from ui_bridge import SEND_TO

GONE = "That screenshot isn't there any more."


class Sender:
    def __init__(self, library, tablet=None, smartboard=None):
        self.library, self.tablet, self.smartboard = library, tablet, smartboard

    def send(self, item_id: str, to: str) -> dict:
        """{"sent": to, "id", "title", "note"} or {"error"}."""
        try:
            return self._send(item_id, to)
        except OSError as exc:  # a disk or a file that went away mid-send
            return {"error": f"Couldn't send it ({exc.strerror or exc}): nothing was sent."}

    def _send(self, item_id: str, to: str) -> dict:
        if to not in SEND_TO:
            return {"error": f"It can go to {' or '.join(SEND_TO)}, not {to!r}."}
        item = self.library.get(item_id) if isinstance(item_id, str) else None
        if item is None:
            return {"error": GONE}
        if to == "smartboard":
            if self.smartboard is None:
                return {"error": "The smartboard isn't set up."}
            try:
                self.smartboard.push(item_id)
            except KeyError:
                return {"error": GONE}
            except ValueError as exc:
                return {"error": f"That screenshot can't be read ({exc}): nothing was sent."}
            note = "It's on the smartboard now."
        else:
            store = getattr(self.tablet, "store", None)
            if store is None:
                return {"error": "The tablet isn't set up."}
            if item_id.startswith("a-"):  # Appy's own: shown again, not copied
                if store.show(item_id[2:]) is None:
                    return {"error": GONE}
            else:
                kind = "smartboard" if item["source"] == "smartboard" else "screenshot"
                try:
                    store.add_image(kind, Path(item["path"]), caption=item["title"], show=True,
                                    origin=item_id)
                except (OSError, ValueError) as exc:
                    return {"error": f"That screenshot can't be read ({exc}): nothing was sent."}
            self.library.mark_sent(item_id, "tablet")
            note = "It's on the tablet now."
        return {"sent": to, "id": item_id, "title": item["title"], "note": note}
