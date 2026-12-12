# What's new in Appy 4.5

## PR 1: the tablet as Appy's screen (jv4.5.0)

- The workbench tablet is my screen now. Its home has two tiles: Dummy's arm and me.
- Ask me to put something on the tablet and it shows up there: the last screenshot I looked at, a
  whiteboard capture, or anything I write, with diagrams drawn properly.
- Type a note on the tablet and it pops up in my chat; click it to copy it, or just say "copy
  that". I see your notes too, so "what did I just write?" works.
- Say "pair the tablet" and I'll read you the code.
- Claude Code sessions can ask you for measurements on the tablet with `appy-request`; I'll tell
  you when one comes in, and with `--wait` your answers go straight back to the session.
- If I'm off, the tablet still opens and the Dummy tile still works.

## PR 2: screen sight (jv4.5.1)

- Say "look at this" and I'll look at your screen and tell you what I see. "Look at this window"
  or "look at both screens" work too. I only look when you ask.
- I know which app you're in, like Claude Code on appy, and for how long. Browser and chat
  titles stay private.
- I can open and close apps: "open the slicer", "close Bambu Studio", "what's open?". Closing is
  like clicking the X, so you still get asked to save. I won't close the terminal I'm running in.
- Ask me to put the last screenshot on the tablet and it goes there.

## PR 5: screen remarks (jv4.5.4)

- Now and then I'll bring up what you're doing on the laptop myself: a long stretch on one
  project, opening the slicer or KiCad, or coming back to a project after a few days away.
- Only when you're at the desk, never on every window switch, and never anything from a browser
  or chat title. Ignore me twice and I'll leave you alone, like my other openers.
