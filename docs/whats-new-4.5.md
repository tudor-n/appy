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

## PR 3: Claude Code sessions and usage (jv4.5.2)

- I hear your Claude Code sessions now. When one needs your permission or asks you something, I
  say so, in focus mode too, and once more if it's still waiting ten minutes later.
- When a long turn finishes in a session you're not looking at, I tell you. Several at once come
  as one line, and if you were out of the room you get them when you're back.
- The tablet's Appy tile shows how many Claudes are waiting on you.
- Ask "how's my Claude usage?" and I'll put the 5-hour and weekly numbers on a card; "put it
  away" closes it. If either goes past 80% I'll warn you, and once more at 95%.

## PR 4: whiteboard capture (jv4.5.3)

- Turn Dummy's camera to the whiteboard and say "grab the whiteboard" (or "for Fifi"). I read it
  in the background and tell you when it's done.
- The text goes on the desk as a note, word for word, the to-dos become tasks, and diagrams come
  out as proper Mermaid. Anything I can't read, I say so; I don't guess.
- It's on the tablet too: the cleaned-up photo, the text and the diagrams. "Copy that" puts it on
  your clipboard, ready for Claude.
- If you forget to turn the camera back, I'll remind you once after a quarter of an hour.
- I find the board even when it's small in the picture on a light wall: by its frame, or by
  asking my model where it is. I only say I can't see it when the model can't either.
- If I can see the board but can't read most of it, I say so and why (usually: it's too small in
  the picture, move the camera closer), show you the photo, and file nothing. A diagram I can't
  read shows as its photo, not as boxes of question marks.

## PR 5: screen remarks (jv4.5.4)

- Now and then I'll bring up what you're doing on the laptop myself: a long stretch on one
  project, opening the slicer or KiCad, or coming back to a project after a few days away.
- Only when you're at the desk, never on every window switch, and never anything from a browser
  or chat title. Ignore me twice and I'll leave you alone, like my other openers.
