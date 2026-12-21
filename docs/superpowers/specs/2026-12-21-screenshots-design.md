# Screenshots: a panel on the workstation, pictures on the Lab Hub's smartboard, boards back

Designed with Tudor, 2026-12-21. A project across two repos: appy (Python side and the
`appy-ui` overlay) and lab-hub (the board in the lab: a kiosk page on a TV, driven by a Wacom pen
and a phone).

## Intent and why
Tudor sketches over screenshots on the lab's board (CAD designs, things to revise) and wants the
result back at his desk, to paste into Claude for brainstorming or revising, or just to keep. Today
screenshots live in a folder he has to dig through, the board's whiteboard holds ink only, and
nothing comes back from the board. He wants every screenshot one click away, and moving one between
the desk, the board and the tablet to take a sentence, a click or a drag.

## Goals
1. **A screenshots panel in Appy's overlay** (a card like the usage and desk cards). "Open my
   screenshots" shows it; "close the screenshots" hides it; its ✕ too. One list, newest first:
   - Tudor's own screenshots (Spectacle's folder, `~/Pictures/Screenshots` by default),
   - the screenshots Appy took when asked to look (kept-but-unshown today) and what he put on the
     tablet,
   - the smartboard pages sent back from the board.
2. **Click** a thumbnail: it's selected and its image is copied to the clipboard (paste anywhere).
3. **Drag** a thumbnail out: into another app (e.g. Claude in the browser) as a file/image, like
   copy-paste; and while a drag is under way two targets appear, **Smartboard** and **Tablet**:
   dropping on one sends it there. The targets show only during a drag.
4. **Three ways to send** a screenshot to the smartboard or the tablet:
   - voice, as today for the tablet: "look at this and send it over to the smartboard";
   - select (click) one in the panel, then say "send it over to the smartboard/tablet": the
     selected one is "this one";
   - drag it onto the Smartboard or Tablet target.
5. **On the board:** a picture that arrives lands in the middle of the smartboard's view at a size
   that fits; each picture is its own object, moved and resized with the pen (and the phone),
   with ink drawn over it. A strip of recent pictures in the smartboard's toolbar pulls one in
   from the board side.
6. **Send to workstation:** a toolbar button sends the whole drawn area (pictures and ink, not just
   the view) as one PNG. Appy saves it in its own folder and it appears at the top of the panel;
   Appy says one short line ("Got the smartboard").

## Non-goals
- Editing screenshots on the workstation (crop, annotate): the board is where drawing happens.
- Sync with the NAS or any cloud; backups.
- The tablet getting drawing tools; it keeps showing items as today.
- Deleting or moving Tudor's screenshot files: the folder is read only.

## Anti-goals (a failure even if it works)
- Anything leaving the workstation without Tudor asking (voice, click+voice, or a drag onto a
  target). Appy's own looked-at screenshots never go to the board or tablet on their own, and the
  board's picture strip lists only what was sent to the board or the tablet, never the panel's
  whole list.
- A panel that's slow to open or stutters with hundreds of screenshots (thumbnails cached, list
  bounded).
- The board's whiteboard getting slow on its weak laptop (Ryzen 3, Vega 3) because of pictures.
- Losing ink or pictures on reload, or old saved pages failing to load.

## Constraints
- appy is a public repo: no IPs, host names, user names or personal paths beyond `~`-relative
  defaults in code, tests, docs or PRs. Tests never reach a real clipboard, screen, tablet or board.
- appy PRs bump VERSION, add WHATS_NEW at the top, update PROTOCOL.md and CLAUDE.md, run the suite.
- The overlay is `appy-ui` (Rust, GTK4, cards drawn with cairo); the clipboard on this KDE desktop
  is Klipper over D-Bus for text (`tablet/clipboard.py`; wl-copy isn't installed): images need
  GTK's own clipboard (`gdk::Clipboard` with a texture) from the overlay.
- lab-hub: no build step, no npm, plain ES modules; animate transform/opacity; input only through
  `pointer.js` events (the pen and the phone); Appy's data only through hub-server's `/api/appy/*`
  proxy; text via `textContent`. Whiteboard pages are stored in the page's localStorage
  (`labhub.wb.page`, packed, with size caps): pictures need their own storage that respects the
  browser's quota (keep image bytes out of the packed ink string).
- The board's path to Appy: hub-server proxies `/api/appy/*` to Appy's tablet server with the
  pairing token; POSTs pass a guard (local Host/Origin, JSON). A PNG upload needs a route of its own
  with a size cap.

## Approaches
**The panel**
- **A. A card in Appy's overlay (picked by Tudor).** Native: clicking copies an image, dragging out
  works the desktop way, the targets sit beside the card, and it opens/closes by voice like his
  other cards. Costs Rust work and an overlay rebuild.
- B. A web page Appy serves in a browser window: quicker, but a separate window, clunkier image
  copying, and "open my screenshots" would launch a browser. Not picked.

**Appy → board:** Appy tells the board through the UiFeed the board already long-polls (a new
message, e.g. `{"type": "whiteboard_add", ...}`), and the board fetches the image through
hub-server like the drops it already can (`/api/tablet/hub/drops/<id>`). Instant, no new polling.
(The alternative, an inbox in the hub snapshot, adds latency for nothing.)

**Board → workstation:** the board posts the PNG to hub-server (a new route, local only, size cap),
which passes it to a new Appy endpoint behind the hub's pairing; Appy stores it in the library.

**Tudor's folder:** Appy reads `~/Pictures/Screenshots` (configurable, read-only), rescanning on a
change (inotify or a cheap periodic scan), thumbnails cached under Appy's data dir.

## Decided with Tudor
- The panel is a card in the overlay (A).
- One click both selects and copies; dragging out works like copy-paste.
- Targets appear only while dragging.
- Three ways to send (voice, click + voice, drag onto a target), to the whiteboard or the tablet.
- The list includes his own screenshots, Appy's looked-at ones, tablet items and returned boards.
- Pictures on the board are separate objects (move, resize), ink over them; a recent-pictures strip
  on the whiteboard; "Send to workstation" sends the whole drawn area as one PNG, kept in its own
  folder, shown at the top of the panel.
- Ink doesn't follow pictures: moving or resizing a picture leaves the ink where it is on the page
  (pictures sit under the ink layer; old pages load unchanged).
- **"Smartboard" is the name of the Lab Hub's board on the TV** (Tudor, 2026-12-21: it avoids any
  clash with the existing commands). Voice: "send it over to the smartboard", "put ... on the
  smartboard". The camera capture of the physical whiteboard stays as it is ("grab/read the
  whiteboard", `whiteboard_call`, `show_on_tablet("last_whiteboard")`, the `whiteboard/` package
  and the tablet's "whiteboard" kind): untouched. In the panel, returned pages are labelled
  "Smartboard", camera photos "Whiteboard".
- **The board's screen is renamed "Smartboard" on the TV** (Start tile, tab, screen title) so what
  Tudor says matches what he sees; internal ids, files and localStorage keys keep their names so
  nothing drawn is lost.
- Work order: three PRs: (1) appy: library, voice, send to board/tablet, receive boards;
  (2) appy-ui: the panel; (3) lab-hub: pictures on the smartboard, the strip, send back, and the screen renamed Smartboard. (3) starts
  after lab-hub's tablet-buttons PR (feat/tablet-keys) is merged, as both change the whiteboard.

## The lead's calls (Tudor may override)
- Returned board pages are kept forever in a visible folder, `~/Pictures/Smartboard/` (configurable),
  never pruned (the tablet store prunes to 20 per kind, so they don't live there).
- A picture sent to the board switches the TV to the whiteboard and wakes its screensaver. Delivery
  survives a board that's off or reloading: Appy keeps a pending list the board acknowledges
  (not only a fire-and-forget UiFeed message); Appy's confirmation doesn't wait for the board.
- With the panel open and a thumbnail selected, "send this" means the selected one; the selection
  clears when the panel closes. Without a selection, "look at this and send it" takes a new
  screenshot, as today.
- The eraser removes ink only; a picture leaves the board by its own delete (a handle or Clear),
  and Undo covers adding, moving, resizing and deleting pictures.

## Left to the builder
Message and endpoint names, the library's ids and index, thumbnail size and cache, how many items
the panel holds (bounded) and its layout, the exact voice phrasings and tool shape (extending
`show_on_tablet` with a destination vs a new tool), picture storage on the board (e.g. IndexedDB
or a size-capped store, with what happens when it's full), resize handles for the pen, the
upload size cap, and the line Appy says.
