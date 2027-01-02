from __future__ import annotations

import ast
import datetime
import json
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Callable
import time
from collections import deque
import httpx

import desk_names
from claude_usage import MENTIONS as claude_usage_named
from clocks import since_boot
from dj import CONTROL_ACTIONS, PLAY_KINDS, PLAYLIST_ACTIONS
from taste import note as music_note
from taste.playlists import _plain as plain_playlist_name
from taste.vibes import only_vibes

WMO_CODES = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "freezing fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "light snow",
    73: "moderate snow",
    75: "heavy snow",
    77: "snow grains",
    80: "rain showers",
    81: "moderate rain showers",
    82: "heavy rain showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}

# Icon names for the UI's weather card, (day, night); the UI draws them in its own
# monochrome style. Not shown to the LLM.
WMO_ICON = {
    0: ("clear", "clear_night"),
    1: ("partly_cloudy", "partly_cloudy_night"),
    2: ("partly_cloudy", "partly_cloudy_night"),
    3: ("cloudy", "cloudy"),
    45: ("fog", "fog"),
    48: ("fog", "fog"),
    51: ("drizzle", "drizzle"),
    53: ("drizzle", "drizzle"),
    55: ("drizzle", "drizzle"),
    56: ("drizzle", "drizzle"),
    57: ("drizzle", "drizzle"),
    61: ("rain", "rain"),
    63: ("rain", "rain"),
    65: ("rain", "rain"),
    66: ("rain", "rain"),
    67: ("rain", "rain"),
    71: ("snow", "snow"),
    73: ("snow", "snow"),
    75: ("snow", "snow"),
    77: ("snow", "snow"),
    80: ("rain", "rain"),
    81: ("rain", "rain"),
    82: ("rain", "rain"),
    85: ("snow", "snow"),
    86: ("snow", "snow"),
    95: ("thunder", "thunder"),
    96: ("thunder", "thunder"),
    99: ("thunder", "thunder"),
}

MAX_FORECAST_DAY = 6

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": (
                "Get the local weather for one day. Day 0 (the default) has the current "
                "conditions plus an hour-by-hour forecast for the next 12 hours, so use it "
                "for questions like 'in 3 hours' or 'at 6 pm'. Days 1-6 are daily "
                "forecasts. Each call also shows the user a weather card, so call it every "
                "time they ask about the weather, temperature, rain or a forecast, even if "
                "you looked something up earlier."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": MAX_FORECAST_DAY,
                        "description": "0 = now/today, 1 = tomorrow, 2 = the day after, ... up to 6.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_mode",
            "description": (
                "Switch how you work with Tudor. 'focus': terse, no jokes, one short "
                "sentence. 'banter': your normal self. The mode stays until you switch it "
                "again. Call it only when Tudor asks to change how you talk or work with "
                "him (e.g. 'lock in', 'focus up', 'ok we're done', 'relax'), never just "
                "because a question is serious."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["banter", "focus"]},
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_music",
            "description": (
                "Play or queue music in Riff (Spotify). kind: track (default), artist, "
                "album, playlist (Tudor's own playlists first), liked (his liked songs; no "
                "query needed), vibe (songs from his music that sound like the query, e.g. "
                "'heavy', 'chill' or 'soldering at 2am'), same_album (another song from the "
                "album of the one playing; no query needed). After a track or a vibe Appy keeps "
                "playing similar songs by himself. queue=true adds one song to the queue "
                "instead of playing it now. Tell Tudor what actually started, from the result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for, e.g. 'Karma Police' or 'gym'; for a vibe, Tudor's words for it. For a song, add its artist whenever Tudor named one anywhere in his message: 'some more prince, i vote kiss' is 'Kiss Prince'."},
                    "kind": {"type": "string", "enum": list(PLAY_KINDS)},
                    "queue": {"type": "boolean"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "music_control",
            "description": (
                "Pause, resume, skip, go back, change the volume, shuffle, repeat or loop the song "
                "(\"put it on loop\", \"keep it on repeat\": repeat_song) or the playlist "
                "(repeat_all), turn repeat off, or check what's playing (now_playing: the song "
                "now and the one before it, on Appy's player or Riff; call it whenever Tudor asks "
                "what's or what was playing, never answer that from memory). next and previous "
                "name the song that started. restart plays the song playing again from its start "
                "(also when it seems stuck or silent). set_volume takes value 0-100."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(CONTROL_ACTIONS)},
                    "value": {"type": "number", "minimum": 0, "maximum": 100},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "music_dislike",
            "description": (
                "Tudor says he doesn't like the song or artist playing now (\"I don't like this "
                "song\", \"never play this again\"). Saves it to his music note, so it is never "
                "picked again, and skips it. target: song (default) or artist. Only for what he "
                "says outright, never guess a dislike. Say what you did, from the result."
            ),
            "parameters": {
                "type": "object",
                "properties": {"target": {"type": "string", "enum": ["song", "artist"]}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "music_playlist",
            "description": (
                "Make or change Tudor's Spotify playlists. create: a new playlist for a vibe "
                "(vibe: his words, e.g. 'heavy' or 'soldering at 2am'; name only if he gave "
                "one; size default 25); then offer to play it. save_session: the songs played "
                "this session as a playlist. add / remove: the song playing now, to or from "
                "the playlist called name. When remove answers with confirm, ask Tudor that "
                "question and call again with confirm: true only after Tudor says yes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(PLAYLIST_ACTIONS)},
                    "name": {"type": "string", "description": "The playlist's name, as Tudor said it."},
                    "vibe": {"type": "string", "description": "What the new playlist should sound like."},
                    "size": {"type": "integer", "minimum": 1, "maximum": 100},
                    "confirm": {"type": "boolean"},
                },
                "required": ["action"],
            },
        },
    },
]

_weather_cache = {"data": None, "ts": 0.0}
CACHE_TTL = 900  # 15 minutes
_http = httpx.Client(timeout=5.0)


def _condition(code) -> str:
    return WMO_CODES.get(code, f"code {code}")


def _fetch_weather() -> dict:
    """Fetch (and cache) current conditions and 7 days, by the day and the hour, from Open-Meteo."""
    lat = os.getenv("WEATHER_LAT", "45.7983")
    lon = os.getenv("WEATHER_LON", "24.1256")
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day"
        f"&hourly=temperature_2m,weather_code,precipitation_probability"
        f"&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
        f"&forecast_days={MAX_FORECAST_DAY + 1}&timezone=auto"
    )
    r = _http.get(url)
    r.raise_for_status()
    data = r.json()
    _weather_cache["data"] = data
    _weather_cache["ts"] = since_boot()
    return data


def _weather_data() -> dict:
    if _weather_cache["data"] and (since_boot() - _weather_cache["ts"] < CACHE_TTL):
        return _weather_cache["data"]
    return _fetch_weather()


def _day(daily: dict, i: int) -> dict:
    return {
        "date": daily["time"][i],
        "weekday": datetime.date.fromisoformat(daily["time"][i]).strftime("%A"),
        "condition": _condition(daily["weather_code"][i]),
        "code": daily["weather_code"][i],
        "high_c": daily["temperature_2m_max"][i],
        "low_c": daily["temperature_2m_min"][i],
        "rain_chance_pct": daily["precipitation_probability_max"][i],
    }


def _local_now(data: dict) -> datetime.datetime:
    """The time where the weather is, as Open-Meteo writes its hours (no timezone on it)."""
    offset = data.get("utc_offset_seconds")
    if offset is None:
        return datetime.datetime.now()
    zone = datetime.timezone(datetime.timedelta(seconds=offset))
    return datetime.datetime.now(zone).replace(tzinfo=None)


def _today(data: dict, now: datetime.datetime) -> dict:
    """Today's forecast, with whether its high and low are past: from the figures alone the model
    told of a past high as one still to come."""
    today, hourly = _day(data["daily"], 0), data["hourly"]
    temps = {t: c for t, c in zip(hourly["time"], hourly["temperature_2m"])
             if t.startswith(today["date"]) and c is not None}
    this_hour = now.strftime("%Y-%m-%dT%H:00")
    for key, extreme in (("high_when", max), ("low_when", min)):
        if not temps:
            break
        peak = extreme(temps.values())
        at = max(t for t, c in temps.items() if c == peak)  # reached twice: the later one counts
        clock = at.split("T")[1]
        today[key] = ("about now" if at == this_hour else f"still to come, around {clock}" if at > this_hour
                      else f"already past, was around {clock}")
    return today


def get_weather(day: int = 0) -> str:
    """Only the requested day, so asking about another day means calling again (which
    is what brings up the UI's weather card)."""
    try:
        day = int(day)
    except (TypeError, ValueError):
        return json.dumps({"error": f"day must be a number from 0 to {MAX_FORECAST_DAY}"})
    if not 0 <= day <= MAX_FORECAST_DAY:
        return json.dumps({"error": f"I only have forecasts up to {MAX_FORECAST_DAY} days ahead"})
    try:
        data = _weather_data()
    except Exception as e:
        return json.dumps({"error": str(e)})

    city = os.getenv("WEATHER_CITY", "Sibiu")
    daily = data["daily"]
    if day > 0:
        return json.dumps({"city": city, "day": day, "forecast": _day(daily, day)},
                          separators=(",", ":"))

    cur, hourly, now = data["current"], data["hourly"], _local_now(data)
    # from the next full hour on: `current` is this one, and the cache can be from the hour before
    coming = [i for i, t in enumerate(hourly["time"]) if datetime.datetime.fromisoformat(t)
              >= now.replace(second=0, microsecond=0)][:12]
    return json.dumps({
        "city": city,
        "day": 0,
        "current": {
            "temp_c": cur["temperature_2m"],
            "feels_like_c": cur["apparent_temperature"],
            "condition": _condition(cur["weather_code"]),
            "wind_kmh": cur["wind_speed_10m"],
            "is_day": bool(cur["is_day"]),
            "code": cur["weather_code"],
        },
        "today": _today(data, now),
        "next_12_hours": [
            {
                "time": hourly["time"][i].split("T")[1],
                "temp_c": hourly["temperature_2m"][i],
                "condition": _condition(hourly["weather_code"][i]),
                "rain_chance_pct": hourly["precipitation_probability"][i],
            }
            for i in coming
        ],
    }, separators=(",", ":"))


# Long-term memory (memory_client.MemoryClient on the Mac's memory service). Only sent
# to the model when MEMORY_URL is set; every schema costs context on every request.
MEMORY_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "memory_read",
            "description": (
                "Read one long-term memory note. slug must be one listed under "
                "[Notes you can read]."
            ),
            "parameters": {
                "type": "object",
                "properties": {"slug": {"type": "string"}},
                "required": ["slug"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_remember",
            "description": (
                "Save a fact to long-term memory. Only call this when the user explicitly "
                "asks you to remember something. Leave out slug for facts about the user "
                "themselves (core memory); give a slug to file it under a note (a new slug "
                "creates the note). Not for tasks, reminders or project specs: use desk_add."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": (
                            "One short, self-contained sentence, e.g. "
                            "'Tudor's lab printer is a Prusa MK4.'"
                        ),
                    },
                    "slug": {
                        "type": "string",
                        "description": (
                            "An existing note from the index when one fits: music for songs, "
                            "artists or genres he likes or dislikes (the DJ reads only that "
                            "note), core for facts about him. A new slug only for a topic no "
                            "note covers."
                        ),
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_forget",
            "description": (
                "Remove a fact from long-term memory. Call this whenever the user asks you to "
                "forget something; nothing is forgotten unless you call it, so never say you "
                "forgot without calling it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "'core' or a note slug"},
                    "text": {
                        "type": "string",
                        "description": "The fact to remove, as it appears in memory.",
                    },
                },
                "required": ["slug", "text"],
            },
        },
    },
]

_memory = None  # a memory_client.MemoryClient, set by main() when memory is on
_NO_MEMORY = json.dumps({"error": "long-term memory isn't set up"})


def set_memory(client) -> None:
    global _memory
    _memory = client


def memory_read(slug: str) -> str:
    return _memory.read(slug) if _memory else _NO_MEMORY


# The DJ reads only the note "music"; the model also made up music-likes, music-dislikes,
# music-preferences... for his music taste (QA 9 Dec: 0/40 landed in "music")
_MUSIC_SLUG = re.compile(r"music[-_].+")


def _note_slug(slug: str | None) -> str | None:
    if slug and _MUSIC_SLUG.fullmatch(slug.strip().lower()):
        return music_note.SLUG
    return slug


def _music_line(text: str) -> str | None:
    """`text` as a line the DJ reads from the music note (taste.note.parse reads only
    `Dislike:` and vibe-labelled lines), or None when it has no such form. A dislike said
    as a sentence ("Tudor hates Nickelback.") gets the label; the parser drops the
    "Tudor hates" itself."""
    line = text.strip()
    label, sep, _ = line.lstrip("-*\u2022 ").partition(":")
    label = label.strip().strip("*_ ").lower()
    if sep and label in ("dislike", "dislikes", *music_note._VIBE_LABELS):
        return line
    if music_note.DISLIKE_SENTENCE.match(line.replace("\u2019", "'")):
        return f"Dislike: {line}"
    return None


def memory_remember(text: str, slug: str | None = None) -> str:
    slug = _note_slug(slug)
    if slug == music_note.SLUG:
        if (line := _music_line(str(text))) is not None:
            text = line  # remember appends, so his other music lines stay
        else:
            # A like ("Tudor likes Radiohead.") has no form the DJ reads, and the music note's
            # token cap is what holds his "never play" lines: core keeps it instead.
            slug = None
    return _memory.remember(text, slug) if _memory else _NO_MEMORY


def memory_forget(slug: str, text: str) -> str:
    if not _memory:
        return _NO_MEMORY
    slug = _note_slug(slug)
    result = _memory.forget(slug, text)
    if slug == music_note.SLUG and _no_line(result):
        # a music like is saved in core (memory_remember): look there too
        if not _no_line(again := _memory.forget("core", text)):
            return again
    return result


def _no_line(result: str) -> bool:
    try:
        return str(json.loads(result).get("error", "")).startswith("no line in")
    except (ValueError, AttributeError):
        return False


# The desk (desk_view.DeskView): tasks, reminders, notes, specs and journals per project.
# Sent to the model only when presence's cameras run (main.py): "I'm taking a break" / "I'm back".
PRESENCE_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "take_break",
            "description": (
                "Tudor says he's taking a break (lying down, stepping away, done for a bit): "
                "on=true, and you won't bring up where he is or nudge him until he's back. He "
                "says he's back: on=false, and the hour before the next break nudge starts "
                "over. Only when he says so."
            ),
            "parameters": {
                "type": "object",
                "properties": {"on": {"type": "boolean"}},
                "required": ["on"],
            },
        },
    },
]

# Sent to the model only while the tablet is on (main.py, APPY_TABLET): the workbench tablet is
# Appy's screen (tablet/)
TABLET_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "show_on_tablet",
            "description": (
                "Put something on the workbench tablet, only when Tudor asks: the last "
                "screenshot you looked at, the last whiteboard capture, or text you write "
                "(Markdown; a ```mermaid block is drawn as a diagram)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "what": {"type": "string", "enum": ["last_look", "last_whiteboard", "text"]},
                    "text": {"type": "string", "description": "for what=text"},
                },
                "required": ["what"],
            },
        },
    },
]

# Sent to the model only while screenshots are on (main.py, APPY_SCREENSHOTS): screenshots/
SCREENSHOT_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "send_screenshot",
            "description": (
                "Send a screenshot to the smartboard (the Lab Hub's board on the TV) or the "
                "workbench tablet when Tudor asks for his screen, this or a screenshot there, "
                "however he says it; also call any other tools he asks for in the same turn. "
                "Sends the one selected in his panel, else his screen now, else your last look. "
                "Not for the whiteboard's camera photo (the whiteboard tool)."
            ),
            "parameters": {
                "type": "object",
                "properties": {"to": {"type": "string", "enum": ["smartboard", "tablet"]}},
                "required": ["to"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshots_panel",
            "description": (
                "Open (open=true) or close (open=false) Tudor's screenshots panel, the card beside "
                "you on his monitor, when he asks, however he says it; also call any other tools "
                "he asks for in the same turn. Not for the smartboard or the tablet (send_screenshot)."
            ),
            "parameters": {
                "type": "object",
                "properties": {"open": {"type": "boolean"}},
                "required": ["open"],
            },
        },
    },
]

# Sent to the model only while looking is on (main.py, APPY_LOOK): look.py
LOOK_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "look",
            "description": (
                "Look at Tudor's screen, only when he asks (\"look at this\"): screen is the "
                "monitor he's working on, screens both, window the one in front. You get a "
                "description back."
            ),
            "parameters": {
                "type": "object",
                "properties": {"at": {"type": "string", "enum": ["screen", "screens", "window"]}},
            },
        },
    },
]

# Sent to the model always (opening works without the activity watcher): apps.py
APPS_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "apps",
            "description": (
                "Open or close an app on the laptop when Tudor asks, or list what's open. "
                "Closing is like clicking its X: save prompts still show. To restart one: close, "
                "then open."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["open", "close", "list"]},
                    "name": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]

# Sent to the model always (claude_watch.py is always made): claude_usage.py
CLAUDE_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "claude_usage",
            "description": (
                "Tudor's Claude plan usage: how much of the five-hour window and of the week "
                "he's used, and when each resets. Each call also shows him the usage card, so "
                "call it every time he asks about his Claude usage or limits, even if you looked "
                "earlier: the numbers change."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

# Sent to the model always, not to the lite one (the board has its own look): backdrop.py
COLORS_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "set_colors",
            "description": (
                "How you yourself look on Tudor's screen, your body and cards: dark, light, or auto "
                "(you pick, by what's behind you). Only when he means you. Not for the lamp or the "
                "LEDs, and not for another app's dark mode (\"VS Code in dark mode\"): you can't change that."
            ),
            "parameters": {
                "type": "object",
                "properties": {"colors": {"type": "string", "enum": ["dark", "light", "auto"]}},
                "required": ["colors"],
            },
        },
    },
]

# Sent to the model only while whiteboard capture is on (main.py, APPY_WHITEBOARD; whiteboard/)
WHITEBOARD_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "whiteboard",
            "description": (
                "Capture the whiteboard, only when he asks for the whiteboard (grab / read "
                "it), never for what Dummy or a camera sees: it runs in the background, files it "
                "on the desk and puts it on the tablet; you get the result later. project: a "
                "slug from [Projects] if he names one."
            ),
            "parameters": {
                "type": "object",
                "properties": {"project": {"type": "string"}},
            },
        },
    },
]

# Sent to the model only when MEMORY_URL is set (see MEMORY_TOOL_SCHEMAS).
DESK_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "desk_add",
            "description": (
                "File something on the desk; call it before saying it is filed. Never use it to tick off or change items (use desk). kind: reminder "
                "(remind me...; put the time in remind, not due), task (something to do), spec (any statement of a fact, part, number or version of a "
                "project, even without a verb like note; also its description or overview, as About: ...), journal (what happened "
                "on a project), note (a loose idea, or a new project with nothing to file yet). project is a slug from [Projects] (or a new one); omit for general. "
                "due/remind: YYYY-MM-DD or YYYY-MM-DD HH:MM."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string",
                             "enum": ["task", "reminder", "note", "spec", "journal"]},
                    "text": {"type": "string", "description": (
                        "One short sentence. For spec: Key: value, one fact per line, several "
                        "facts on several lines (e.g. \"Wrist servo: MG996R, 180°\\nFrame: "
                        "aluminium\"); the same key later replaces the old value. About: says what the "
                        "project is and does (its overview).")},
                    "project": {"type": "string"},
                    "due": {"type": "string"},
                    "remind": {"type": "string"},
                    "prio": {"type": "string", "enum": ["high", "normal", "low"],
                             "description": "high for urgent, low for no rush."},
                },
                "required": ["kind", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desk",
            "description": (
                "Show or change things on the desk. agenda: what is due, open or to do (project optional). "
                "projects: list them. open: put a project's overview/spec/tasks/journal/notes on the "
                "card (project + part, overview if none; show my fifi tasks is open fifi tasks); close: close the card. read/search: get text for "
                "yourself to answer a question. done: tick an item off (mark X as done). change/delete: an existing item. "
                "done/change/delete take its id or query words (never search first to move, tick or change something); change sets due, remind (a new "
                "date; push/reschedule a reminder = remind), prio, or move_to (to move an item to another project). rename: give a project "
                "a new name (project + text, the new name). delete_project: delete a whole project with "
                "everything in it, only when asked to delete the project itself (Undo brings it back). "
                "remove_spec: take a line out of a project's spec (project + text, the line's key). "
                "project is a slug from [Projects]."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["agenda", "projects", "open", "close", "search", "read",
                                        "done", "change", "delete", "rename", "delete_project",
                                        "remove_spec"]},
                    "project": {"type": "string"},
                    "query": {"type": "string"},
                    "part": {"type": "string", "enum": ["overview", "spec", "tasks", "journal", "notes"]},
                    "id": {"type": "string", "description": "Item id, e.g. t-1a2b."},
                    "due": {"type": "string"},
                    "remind": {"type": "string", "description": "New reminder date: push the dentist to Tuesday sets remind."},
                    "prio": {"type": "string", "enum": ["high", "normal", "low"]},
                    "text": {"type": "string"},
                    "move_to": {"type": "string", "description": "Move an item here: move the filament task to fifi is action change, query filament, move_to fifi, no search first."},
                },
                "required": ["action"],
            },
        },
    },
]

_desk = None  # a desk_view.DeskView, set by main() when memory is on
_NO_DESK = json.dumps({"error": "the desk isn't set up"})
_desk_slugs: set[str] = set()  # every project slug, even ones with no keywords (appy)
_desk_matcher: dict[str, set[str]] = {}  # project slug -> keywords that name it


def set_desk(view) -> None:
    global _desk
    _desk = view


_desk_projects: list[dict] = []  # {slug, title} of each, for desk_names


def set_desk_projects(projects: list[dict]) -> None:
    """Rebuild what known_project matches against (DeskView calls this when projects change)."""
    from note_attach import _keywords
    global _desk_matcher, _desk_slugs, _desk_projects
    slugs = {str(p.get("slug") or "") for p in projects if p.get("slug")}
    matcher = {}
    for p in projects:
        slug = str(p.get("slug") or "")
        if slug and (words := _keywords(slug, str(p.get("title") or ""))):
            matcher[slug] = words
    # New objects, swapped in: forced_call may be reading the old ones on another thread
    _desk_matcher, _desk_slugs, _desk_projects = matcher, slugs, [dict(p) for p in projects]


def known_project(words: str) -> str | None:
    """The slug of the project `words` names (whole words), the one matching most keywords."""
    said = set(re.findall(r"[a-z0-9]+", words.lower()))
    best, best_n = None, 0
    for slug, keywords in _desk_matcher.items():
        if (n := len(keywords & said)) > best_n:
            best, best_n = slug, n
    return best


_HOUR_WORD = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)"
# Words that give a reminder its time: "at 9", "in a minute", "9:30 pm", "tonight", "on friday",
# "the 8th", "8 december"... Generous on purpose: a false match only keeps the model's time.
_SAID_TIME = re.compile(
    r"\b(?:at|by|around|before|after|until|till)\s+(?:\d|" + _HOUR_WORD
    + r"\b|noon|midnight|half|quarter|lunch|dinner|breakfast)"
    r"|\bin\s+(?:\S+\s+){0,3}?(?:sec(?:ond)?|min(?:ute)?|h(?:ou)?r|day|week|month|moment|bit"
    r"|while)s?\b"
    r"|\b(?:sec(?:ond)?|min(?:ute)?|h(?:ou)?r)s?\b|\b\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\b\.?|h\b)"
    r"|\b\d{1,2}:\d{2}\b|o'?clock|\b(?:half|quarter)\s+(?:past|to)\b"
    r"|\bin\s+\d+(?:\s*(?:[smh]|mins?|hrs?|secs?))?\b|\b(?:now|right away|straight away|asap|immediately|today|tonight|tomorrow"
    r"|tmrw|morning|afternoon|evening"
    r"|noon|midnight|weekend|next\s+(?:week|month|year))\b"
    r"|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b"
    r"|\b(?:january|february|march|april|june|july|august|september|october|november|december)\b"
    r"|\b" + _MONTH + r"\.?\s+\d|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH + r"\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}\b",
    re.IGNORECASE)


def _invented_remind(remind: str, said: str, at: datetime.datetime | None) -> bool:
    """A remind time the model made up: the turn's own minute, and Tudor's words (`said`: this
    message and his one before) name no time. For "remind me to look into the nas" Gemma set remind to the stamp's
    minute in 12/30 runs, so the reminder went off at once (QA 9 Dec: 12/12 inventions were
    that minute exactly, 0/10 dated reminders were). Telling it so in the schema made it skip
    the forced call, so the guard is here."""
    value = str(remind).strip()
    if not said or at is None or not re.match(r"\d{4}-\d{2}-\d{2}[ T]\d", value):
        return False  # no words of his, or a date alone: nothing to judge
    try:
        when = datetime.datetime.fromisoformat(value).replace(tzinfo=None)
    except ValueError:
        return False  # the desk's own check answers it
    same_minute = when.replace(second=0, microsecond=0) == at.replace(second=0, microsecond=0)
    return same_minute and not _SAID_TIME.search(said)


def _said_for_remind() -> str:
    """His words a remind time may come from: this message, and his one before when this is
    only a follow-up to it ("remind me in a minute to..." "yes please") a few minutes later.
    A new reminder request is judged by its own words only."""
    said, before, before_at, at = (_turn["text"], _turn["before"], _turn["before_at"],
                                   _turn["at"])
    if (said and before and before_at and at and not re.search(r"\bremind", said, re.I)
            and at - before_at <= FOLLOW_UP_WINDOW):
        return f"{before}\n{said}"
    return said


FOLLOW_UP_WINDOW = datetime.timedelta(minutes=5)

# Said with a desk_add whose remind time was dropped: else he hears "I'll remind you".
NO_TIME_SAID = ("Saved as a task with no time, so no reminder will go off. Don't say you'll "
                "remind him; ask Tudor when, if he wants one.")


def _no_time(raw: str) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(data, dict) or "error" in data:
        return raw
    return json.dumps({**data, "note": NO_TIME_SAID}, ensure_ascii=False)


def _means_project(slug: str) -> bool:
    """Whether he named `slug` this turn, or it's the one open on the desk: "rename this project"
    with neither renamed Appy (live 26 Dec)."""
    if getattr(_desk, "open_project", lambda: None)() == slug:
        return True
    project = next((p for p in _desk_projects if p.get("slug") == slug), {"slug": slug})
    said = set(desk_names.words(_VOCATIVE.sub("", turn_text(), count=1)))
    # the new name may hold its words too: "rename this project into mark 2 ninurta"
    said_old = set(desk_names.words(re.split(r"\b(?:to|into|as)\b", turn_text(), maxsplit=1, flags=re.I)[0])) & said
    return any(w in said_old for name in (slug, project.get("title")) for w in desk_names.words(name)
               if not w.isdigit())


_MAKE_PROJECT = re.compile(
    r"\b(?:new|create|start|make|open|set\s+up)\b[^.?!]*\bproject\b|\bas\s+a\s+(?:new\s+)?project\b", re.I)


def _spoken_name(slug) -> str:
    return " ".join(re.sub(r"[-_]+", " ", str(slug)).split())


def _desk_project(name, tool: str, call: dict, key: str = "project",
                  may_make: bool = False) -> tuple[str, str | None]:
    """(the slug `name` means, None), or (name, a question for Tudor) when it's none of his
    projects: a miss used to make a new one without a word. The question's yes makes `call`."""
    if not _desk_projects:  # not known yet (the Mac is down), or none: the desk decides
        return name, None
    slug, maybe = desk_names.resolve(name, _desk_projects)
    if slug:
        return slug, None
    if may_make and (_said_yes_to(tool, call) or _MAKE_PROJECT.search(turn_text())):
        return name, None
    if len(maybe) == 1:
        title = maybe[0].get("title") or maybe[0]["slug"]
        return name, _ask_first(tool, {**call, key: maybe[0]["slug"]},
                                f"There's no project called {_spoken_name(name)}. Did you mean {title}?")
    if maybe:
        titles = " or ".join(str(p.get("title") or p["slug"]) for p in maybe[:3])
        return name, json.dumps({"say": f"Which project: {titles}?", "note": NOTHING_DONE})
    if may_make:
        return name, _ask_first(tool, call, f"There's no project called {_spoken_name(name)}. Want me to make one?")
    return name, None  # the desk's own "no project" error


def desk_add(kind: str, text: str, project: str | None = None, due: str | None = None,
             remind: str | None = None, prio: str | None = None,
             section: str | None = None) -> str:
    """`section` is no longer offered (a spec is one list); one sent anyway is dropped."""
    if not _desk:
        return _NO_DESK
    said = turn_text()
    if project not in (None, "", "general"):
        call = {k: v for k, v in (("kind", kind), ("text", text), ("project", project), ("due", due),
                                  ("remind", remind), ("prio", prio)) if v is not None}
        project, ask = _desk_project(project, "desk_add", call, may_make=True)
        if ask:
            return ask
    dropped = remind is not None and _invented_remind(remind, _said_for_remind(),
                                                      turn_time())
    if dropped:
        print(f"[desk] dropped remind {remind!r}: it's now and {said!r} names no time")
        remind = None  # a reminder without one is filed as a task ("no time given")
    # The model, told there's no time, may file it again: this turn, it's the same item
    again = (kind, " ".join(str(text).lower().split()), project)
    if remind is None and again in _turn["no_time"]:
        return _turn["no_time"][again]
    fields = {"kind": kind, "text": text, "project": project, "due": due, "remind": remind,
              "prio": prio}
    raw = _desk.add(said=said, **{k: v for k, v in fields.items() if v is not None})
    if dropped:
        raw = _turn["no_time"][again] = _no_time(raw)
    return raw


def desk(action: str, project=None, query=None, part=None, id=None, due=None, remind=None,
         prio=None, text=None, move_to=None, new_name=None) -> str:
    if not _desk:
        return _NO_DESK
    if action == "rename" and not text:
        text = new_name  # the model's own name for it (live 25 and 26 Dec)
    call = {k: v for k, v in (("action", action), ("project", project), ("query", query), ("part", part),
                              ("id", id), ("due", due), ("remind", remind), ("prio", prio),
                              ("text", text), ("move_to", move_to)) if v is not None}
    for key in ("project", "move_to"):
        if call.get(key) not in (None, "", "general"):
            call[key], ask = _desk_project(call[key], "desk", call, key, may_make=key == "move_to")
            if ask:
                return ask
    project, move_to = call.get("project"), call.get("move_to")
    if action == "delete_project" and project and not _said_yes_to("desk", call):
        title = next((p.get("title") for p in _desk_projects if p.get("slug") == project), None) or project
        return _ask_first("desk", call, f"Delete the whole {title} project, with everything in it?")
    if action == "rename" and project and text and not _said_yes_to("desk", call) \
            and not _means_project(project):
        title = next((p.get("title") for p in _desk_projects if p.get("slug") == project), None) or project
        return _ask_first("desk", call, f"Rename {title} to {text}?")
    if action == "read" and not part:  # left out, it would silently be the spec
        part = named_part(turn_text())
    return _desk.run(action, project=project, query=query, part=part, id=id, due=due,
                     remind=remind, prio=prio, text=text, move_to=move_to)


_dj = None  # a dj.DJ, set by main()
_NO_DJ = json.dumps({"error": "Music isn't set up."})


def set_dj(dj) -> None:
    global _dj
    _dj = dj


def play_music(query: str = "", kind: str = "track", queue: bool = False) -> str:
    if not _dj:
        return _NO_DJ
    looped = kind == "track" and not queue and _AND_LOOP.search(turn_text())
    raw = _dj.play_music(query=_AND_LOOP.sub("", str(query or "")) if looped else query, kind=kind, queue=queue)
    if not looped or "error" in (played := json.loads(raw)):
        return raw
    # one forced round makes one call: the loop was dropped, and he said it was on (27 Dec)
    loop = json.loads(_dj.music_control("repeat_song"))
    return json.dumps({**played, **({"loop_error": loop["error"]} if "error" in loop else {"repeat": "song"})},
                      ensure_ascii=False)


# "play hells bells and loop it", "play X, put it on repeat"
_AND_LOOP = re.compile(
    r"\s*(?:,|\band\b|\bthen\b)+\s*(?:then\s+)?(?:(?:loop|repeat)\s+(?:it|this|that)"
    r"|(?:put|play|keep|have|leave)\s+(?:it|this|that)\s+(?:playing\s+)?on\s+(?:a\s+)?(?:loop|repeat))\b[\s.!]*"
    r"(?:(?:please|pls|for\s+me|bro|bud|man|appy)[\s.!]*)*$", re.IGNORECASE)


def music_control(action: str = "", value: float | None = None) -> str:
    return _dj.music_control(action=action, value=value) if _dj else _NO_DJ


def music_dislike(target: str = "song") -> str:
    return _dj.music_dislike(target=target) if _dj else _NO_DJ


def music_playlist(action: str = "", name: str = "", vibe: str = "", size: int = 25,
                   confirm: bool = False) -> str:
    if not _dj:
        return _NO_DJ
    return _dj.music_playlist(action=action, name=name, vibe=vibe, size=size, confirm=confirm)


_power_strip = None  # a power_strip.PowerStrip, set by main() when POWER_STRIP_CMD is set
_NO_POWER_STRIP = json.dumps({"error": "The power strip isn't set up."})


def set_power_strip(strip) -> None:
    global _power_strip
    _power_strip = strip


def power_strip_status() -> str:
    return _power_strip.status() if _power_strip else _NO_POWER_STRIP


def power_strip_switch(outlet: str = "", on: bool = True) -> str:
    if _power_strip and _robots is not None and (why := _robots.outlet_guard(outlet, on)):
        return json.dumps({"error": why})
    return _power_strip.switch(outlet, on) if _power_strip else _NO_POWER_STRIP


_robots = None  # robots.Robots (Dummy, fifi), set by main()
_NO_ROBOTS = json.dumps({"error": "The robots aren't set up."})


def set_robots(robots) -> None:
    global _robots
    _robots = robots


def dummy(say: str = "") -> str:
    return _robots.tool_dummy(say) if _robots else _NO_ROBOTS


def dummy_power(on=True, tudor_says_parked=False) -> str:
    return _robots.tool_dummy_power(on, tudor_says_parked) if _robots else _NO_ROBOTS


def robot_status(robot: str = "dummy") -> str:
    return _robots.tool_robot_status(robot) if _robots else _NO_ROBOTS


def fifi(say: str = "") -> str:
    return _robots.tool_fifi(say) if _robots else _NO_ROBOTS


# "everything" out of Fifi clears her list, so it takes his own words that she's empty now, and never
# a question (the model did it on "what's in Fifi?", live 2 Jan)
_EMPTIED = re.compile(r"\b(?:took|taken|emptied|empty|cleared|grabbed|got|removed|pulled|unloaded)\b", re.IGNORECASE)
_ASKS_IF = re.compile(r"\bwhat\b|\b(?:did|have|has|had)\s+(?:I|we|she|you)\b|^\W*(?:(?:hey\s+)?(?:appy|fifi)\W+)?(?:is|isn't|was|how|does)\b",
                      re.IGNORECASE)


def fifi_load(put_in=None, took_out=None) -> str:
    from robots.fifi import is_everything
    from robots.fifi_lines import built_in
    if built_in(turn_text(), put_in):
        return json.dumps({"error": "That's a new part of hers, not something she carries: nothing to note."})
    if any(is_everything(n) for n in (took_out if isinstance(took_out, list) else [took_out])) \
            and (not _EMPTIED.search(turn_text()) or _ASKS_IF.search(turn_text())):
        return json.dumps({"error": "He didn't say he took everything out, so nothing is changed. "
                                    "What's in her: robot_status."})
    return _robots.tool_fifi_load(put_in, took_out) if _robots else _NO_ROBOTS


def robot_chatty(level: str = "max") -> str:
    return _robots.tool_robot_chatty(level) if _robots else _NO_ROBOTS


def robot_call(text: str) -> "ForcedCall | None":
    """The forced call for a clear request about Dummy (robots/intents.py): only in banter, and
    only while Dummy is set up. In focus Tudor talks to Dummy himself. The command is pinned:
    Dummy's own matcher reads it, so the model's rewording ("retrieve the pliers") can't lose it."""
    if _robots is None or _robots.dummy is None or _mode["value"] != "banter":
        return None
    from robots.intents import chatty_request, robot_request
    if level := chatty_request(text):  # testing him and Dummy: Tudor asks Appy, not Dummy
        return ForcedCall("robot_chatty", {"level": level}, pinned=("level",))
    if not (req := robot_request(text)):
        return None
    name, args = req
    return ForcedCall(name, args, pinned=tuple(args))


_led_strip = None  # a led_strip.LedStrip, set by main() when the strip CLI has a [light]
_NO_LED_STRIP = json.dumps({"error": "The LED strip isn't set up."})


def set_led_strip(strip) -> None:
    global _led_strip
    _led_strip = strip


def led_strip_status() -> str:
    return _led_strip.status() if _led_strip else _NO_LED_STRIP


def led_strip_set(on=None, white=None, color=None, brightness=None, change=None) -> str:
    if not _led_strip:
        return _NO_LED_STRIP
    return _led_strip.set(on=on, white=white, color=color, brightness=brightness, change=change)


_printer = None  # a printer.Printer, set by main() when PRINTER_IP etc. are set
_NO_PRINTER = json.dumps({"error": "The 3D printer isn't set up."})


def set_printer(printer) -> None:
    global _printer
    _printer = printer


def printer_status() -> str:
    return _printer.status_json() if _printer else _NO_PRINTER


def printer_light(on: bool = True) -> str:
    return _printer.light(on) if _printer else _NO_PRINTER


_tablet = None  # the workbench tablet (tablet.hub.Tablet), set by main()
_NO_TABLET = json.dumps({"error": "The tablet isn't set up."})


def set_tablet(tablet) -> None:
    global _tablet
    _tablet = tablet


def show_on_tablet(what: str = "", text: str | None = None) -> str:
    if not _tablet:
        return _NO_TABLET
    if what == "last_look" and _turn["text"] and (selected := _send_selected("tablet")) is not None:
        return selected  # "send it to the tablet" with one selected in his panel: that one
    failed = _turn["look_failed"]
    if what == "last_look" and _look is not None and ("look" not in _turn["tools"] or failed):
        stale = _tablet_age("look")
        wanted = tablet_look_wanted(_turn["text"], stale is None or stale > _tablet_stale_after())
        if wanted == "robot":
            return json.dumps({"error": "Nothing was sent to the tablet. " + LOOK_ROBOT_ERROR})
        if wanted == "look" and failed:  # QA 13 Dec: its look failed; the old one isn't the screen now
            return json.dumps({"error": f"Nothing was sent to the tablet: {failed}"})
        if wanted == "look":
            return _look_then(_turn["text"], lambda: json.loads(_tablet.show("last_look")),
                              "on the tablet")
    return _tablet.show(what, text)


def _tablet_age(kind: str) -> float | None:
    age = getattr(_tablet, "age_of_latest", None)
    return age(kind) if age else None


def _tablet_stale_after() -> float:
    from tablet.hub import STALE_AFTER_S
    return STALE_AFTER_S


def _latest_look_id() -> str | None:
    newest = _tablet.store.latest("look") if getattr(_tablet, "store", None) is not None else None
    return newest and newest.get("id")


def _look_then(said: str, send: Callable[[], dict], where: str) -> str:
    """show_on_tablet("last_look") or send_screenshot for a turn that means the screen as it is
    now: a new look first (the look tool's own guards and all), then `send` puts that screenshot
    `where` it goes ("on the tablet"). If no new screenshot was kept, nothing is sent: never the
    old one in its place."""
    before = _latest_look_id()
    at = "screens" if _BOTH_SCREENS.search(said) else "window" if _A_WINDOW.search(said) else "screen"
    result = look(at)
    _turn["tools"].insert(len(_turn["tools"]) - 1, "look")  # it ran before this send
    _turn["tablet_look"] = result
    looked = json.loads(result)
    if _latest_look_id() in (None, before):
        why = looked.get("error") or "the new screenshot wasn't kept"
        return json.dumps({"error": f"Nothing was sent {where.replace('on the', 'to the', 1)}: {why}"})
    shown = send()
    if "error" not in shown:
        shown["note"] = f"Took a new screenshot just now; it's {where} now."
    shown.update({k: looked[k] for k in ("looked_at", "description", "in_front") if k in looked})
    if "error" in looked and "error" not in shown:
        shown["description_error"] = looked["error"]
    return json.dumps(shown)


_screenshots = None  # screenshots.Screenshots (library, panel, sender, smartboard), set by main()
_NO_SCREENSHOTS = json.dumps({"error": "Screenshots aren't set up."})
# A send goes only to a place his turn names: the model picks send_screenshot (and anything else he
# asked for in the same breath), this only checks he said where. A self-started turn (no words)
# never sends. The anti-goal is anything leaving the workstation without him asking
_PLACE_NAMED = {
    "smartboard": re.compile(r"\bsmart\s?-?boards?\b|\b(?:the|my)\s+board\b|\btv\b", re.IGNORECASE),
    "tablet": re.compile(r"\btablets?\b", re.IGNORECASE),
}
# A turn that also sends something somewhere ("play some music and send it to the smartboard"):
# a forced round offers one tool, so no forced route takes it; the model does all of it
_SEND_VERB = re.compile(r"\b(?:send|put|throw|move|push|stick|pop|drop|share|show|beam|toss|get)\b",
                        re.IGNORECASE)
_SEND_AIMED = re.compile(
    _SEND_VERB.pattern + r"[^.?!;]{0,80}?"
    r"\b(?:to|on|onto)\s+(?:the\s+|my\s+)?(?:smart\s?-?boards?|boards?|tvs?|tablets?)\b", re.IGNORECASE)
# ...but a send inside a clause for later isn't a send now: "remind me in 20 minutes to send it to
# the smartboard" is the desk's, and sends nothing. Clauses split at punctuation and at and/then/
# but; one with no send verb of its own goes with the clause before it ("remind me to send it to
# the smartboard and the tablet")
_DEFERRED = re.compile(
    r"\b(?:remind|remember|don'?t\s+forget|later|tomorrow|tonight"
    r"|in\s+(?:a|an|\d+|a\s+few|\w+)\s+(?:sec|second|min|minute|hour)s?)\b", re.IGNORECASE)
_CLAUSE_BREAK = re.compile(r"[.;!?,]|\b(?:and|then|but)\b", re.IGNORECASE)


def _said_for_now(said: str, verb: re.Pattern = _SEND_VERB) -> str:
    """His words without the clauses meant for later (_DEFERRED); a clause with a `verb` of its own
    is a new ask."""
    kept, deferred = [], False
    for clause in _CLAUSE_BREAK.split(said):
        deferred = bool(_DEFERRED.search(clause)) or (deferred and not verb.search(clause))
        if not deferred:
            kept.append(clause)
    return ", ".join(kept)


# ...and with a screenshot selected in the open panel, "send it" means that one, unless he names
# the screen or a new screenshot ("take a new screenshot and send it to the smartboard"). "The
# smartboard's screen" is the place, not his screen
_PLACE_SCREEN = re.compile(r"\b(?:smart\s?-?board|tablet|tv|board)(?:'s)?\s+(?:screens?|displays?)\b",
                           re.IGNORECASE)
_NAMES_SCREEN = re.compile(
    r"\b(?:screens?|monitors?|desktop|window)\b(?!\s*(?:shot|grab|cap))"
    r"|\b(?:take|grab|snap|make)\s+(?:a\s+|another\s+)?(?:new\s+|fresh\s+)?(?:screen\s?shot|screen\s?grab|snapshot)",
    re.IGNORECASE)


def set_screenshots(shots) -> None:
    global _screenshots
    _screenshots = shots


def _send_selected(to: str) -> str | None:
    """With a screenshot selected in his open panel, "send it" means that one, unless his turn
    names the screen or a new screenshot: sends it `to` the smartboard or the tablet and returns
    the result, else None (send_screenshot and show_on_tablet("last_look") go on their usual way)."""
    if _screenshots is None or not (selected_id := _screenshots.panel.selected_id()):
        return None
    if _NAMES_SCREEN.search(_PLACE_SCREEN.sub(" ", _turn["text"].replace("\u2019", "'"))):
        return None
    if _screenshots.library.get(selected_id) is None:
        return json.dumps({"error": "The screenshot he selected in his panel isn't there any "
                                    "more: nothing was sent. Tell him."})
    result = _screenshots.sender.send(selected_id, to)
    if "error" not in result:
        result["selected"] = True
    return json.dumps(result)


# "now look at this and send it over" right after one to the smartboard goes there too (24 Dec:
# refused, and he said it was already there)
SEND_AGAIN_S = 600.0
_SEND_IT = re.compile(r"\b(?:send|put|throw|move|push|stick|pop|drop|beam|toss|get)\s+(?:it|this|that|them|these|those"
                      r"|(?:this|that|the\s+(?:next|new|other))\s+(?:one|view|angle))\b"
                      r"(?:\s+(?:over|up|there|too|also|as\s+well|again|please|bro|bud|now)\b)+", re.IGNORECASE)
_last_send: dict | None = None  # {"to", "at"}


def _sent_there_just_now(to: str, said: str) -> bool:
    """Whether he says to send another one ("send it over too") and names no place, soon after
    one went `to` there."""
    if not _last_send or _last_send["to"] != to or time.monotonic() - _last_send["at"] > SEND_AGAIN_S:
        return False
    return bool(_SEND_IT.search(_said_for_now(said))) and not any(p.search(said) for p in _PLACE_NAMED.values())


def send_screenshot(to: str = "") -> str:
    global _last_send
    raw = _send_screenshot(to)
    if "error" not in json.loads(raw):
        _last_send = {"to": to, "at": time.monotonic()}
    return raw


def _send_screenshot(to: str = "") -> str:
    if _screenshots is None:
        return _NO_SCREENSHOTS
    if to not in ("smartboard", "tablet"):
        return json.dumps({"error": "to must be smartboard or tablet"})
    said = _turn["text"].replace("\u2019", "'")
    again = _sent_there_just_now(to, said)
    if not again and not _PLACE_NAMED[to].search(said):
        return json.dumps({"error": f"He didn't ask to send anything to the {to}: nothing was sent."})
    if not again and not _PLACE_NAMED[to].search(_said_for_now(said)):
        return json.dumps({"error": "He asked to send it later, not now: nothing was sent."})
    if (selected := _send_selected(to)) is not None:
        return selected
    if to == "tablet":
        return show_on_tablet("last_look")  # today's path, untouched
    if _screenshots.smartboard is None:
        return json.dumps({"error": "The smartboard isn't set up."})
    failed = _turn["look_failed"]
    if _look is not None and _tablet is not None and ("look" not in _turn["tools"] or failed):
        stale = _tablet_age("look")
        wanted = tablet_look_wanted(said, stale is None or stale > _tablet_stale_after())
        if wanted == "robot":
            return json.dumps({"error": "Nothing was sent to the smartboard. " + LOOK_ROBOT_ERROR})
        if wanted == "look" and failed:
            return json.dumps({"error": f"Nothing was sent to the smartboard: {failed}"})
        if wanted == "look":
            return _look_then(said, lambda: _screenshots.sender.send("a-" + _latest_look_id(), "smartboard"),
                              "on the smartboard")
    newest = _tablet.store.latest("look") if getattr(_tablet, "store", None) is not None else None
    if newest is None:
        from tablet.hub import NO_LOOK
        return json.dumps({"error": NO_LOOK})
    result = _screenshots.sender.send("a-" + newest["id"], "smartboard")
    if "error" not in result:
        result.update(_tablet._age_note("look", newest, where="on the smartboard"))
    return json.dumps(result)


# His screenshots panel (the overlay's card, on his monitor), opened and closed by the model however
# he says it ("show me my screenshots", "pull up my screenshots and play some music"). A turn that
# names his screenshots now is never forced (forced_call returns None): "play some music and open my
# screenshots" would lose the panel to play_music. A clause for later ("remind me tomorrow to open
# my screenshots") goes with the clause before it, as for a send, unless it has a verb of its own
_PANEL_NAMED = re.compile(r"\bscreen\s?-?shots\b|\bscreen\s?-?shot\s+panel\b", re.IGNORECASE)
_PANEL_VERB = re.compile(r"\b(?:open|close|show|hide|bring|pull|put|where|see|look|view|check)\b",
                         re.IGNORECASE)


def screenshots_panel(open=True) -> str:
    if _screenshots is None:
        return _NO_SCREENSHOTS
    if isinstance(open, str):
        open = open.strip().lower() in ("true", "yes", "1", "open")
    # a self-started turn (a remark, a page back from the smartboard) has no words of his: he
    # didn't ask, so his panel stays as it is
    if not _turn["text"].strip():
        return json.dumps({"error": "He didn't ask: his screenshots panel was left as it is."})
    panel = _screenshots.panel
    if open:
        count = panel.open()
        if not count:
            return json.dumps({"open": True, "count": 0, "note": "There aren't any screenshots yet."})
        return json.dumps({"open": True, "count": count,
                           "note": f"His screenshots panel is open on his monitor: {count} screenshots."})
    if not panel.is_open:
        return json.dumps({"open": False, "note": "It was already put away."})
    panel.close()
    return json.dumps({"open": False, "note": "Put away."})


_claude = None  # claude_watch.ClaudeWatch, set by main()
_NO_CLAUDE = json.dumps({"error": "Claude usage isn't set up."})


def set_claude(watch) -> None:
    global _claude
    _claude = watch


def claude_usage() -> str:
    return _claude.usage_tool() if _claude else _NO_CLAUDE


_look = None  # look.Look, set by main() unless APPY_LOOK=0
_apps = None  # apps.Apps, set by main()


_backdrop = None


def set_backdrop(backdrop) -> None:
    global _backdrop
    _backdrop = backdrop


def set_colors(colors: str) -> str:
    colors = str(colors).strip().lower()
    if colors not in ("dark", "light", "auto"):
        return json.dumps({"error": f"Unknown colours: {colors}. Use dark, light or auto."})
    if _backdrop is None:
        return json.dumps({"error": "Your colours can't be changed right now."})
    _backdrop.choose(colors)
    return json.dumps({"colors": colors})


def set_look(looker) -> None:
    global _look
    _look = looker


def set_apps(apps_) -> None:
    global _apps
    _apps = apps_


# Live, 12 Dec (mock main): "check out this song, it's sick" made Gemma call look, 2 of 2. A turn
# about the music that doesn't name the screen gets no screenshot (the router never forces those)
_LOOK_MUSIC = re.compile(r"\b(?:songs?|tracks?|tunes?|music|album|playlist|beat|banger|listen\w*)\b",
                         re.IGNORECASE)
_LOOK_SCREEN_WORDS = re.compile(r"\b(?:screens?|monitor|window|look(?:ing)?|see)\b", re.IGNORECASE)
# QA 12 Dec: "look at Dummy" and "take a look at the arm" made Gemma take a screenshot (6 of 6),
# then describe the robot from it. A turn about a robot that doesn't name the screen gets none
_LOOK_ROBOT = re.compile(r"\b(?:dummy|dummie|dumby|fifi|robots?|(?:the|robot|robotic)\s+arm)\b",
                         re.IGNORECASE)
_LOOK_ON_SCREEN = re.compile(r"\b(?:screens?|monitor|window|display|app|tab|laptop)\b", re.IGNORECASE)
LOOK_ROBOT_ERROR = ("He means the robot itself, on the workbench, not his screen: a screenshot "
                    "can't show it. Answer without looking, and don't describe what you can't see.")


def about_a_robot(text: str) -> bool:
    """The turn is about Dummy or fifi themselves, not something on the screen."""
    return bool(_LOOK_ROBOT.search(text)) and not _LOOK_ON_SCREEN.search(text)


def look(at: str = "screen") -> str:
    if not _look:
        return json.dumps({"error": "Looking at the screen is off."})
    if _turn["tablet_look"] is not None:  # show_on_tablet took this turn's look already
        return _turn["tablet_look"]
    said = _turn["text"]
    if _LOOK_MUSIC.search(said) and not _LOOK_SCREEN_WORDS.search(said):
        return json.dumps({"error": "He's talking about the music, not his screen: answer without "
                                    "looking."})
    if about_a_robot(said):
        return json.dumps({"error": LOOK_ROBOT_ERROR + (
            " robot_status tells whether Dummy is on, awake, busy or holding something."
            if _robots is not None and _robots.dummy is not None else "")})
    before = _latest_look_id() if _tablet else None
    result = _look.look(at)
    kept = _tablet is None or _latest_look_id() not in (None, before)
    _turn["look_failed"] = None if kept else json.loads(result).get("error") or "the new screenshot wasn't kept"
    return result


# Dummy's app is his: the robots open it at wake-up and close it at bedtime, in order (Live,
# start pose, parking). QA 12 Dec: "Dummy's app froze, restart it" made Gemma close it with apps,
# then say it was back up. Closing it by itself could drop an arm that's holding itself up
_DUMMY_APP_NAMES = re.compile(r"\b(?:dumm(?:y|ie)|dumby|(?:robot(?:ic)?\s+)?arm)\b", re.IGNORECASE)
_SAYS_CLOSE = re.compile(r"\b(?:clos|quit|exit|kill|shut|get\s+rid)", re.IGNORECASE)
DUMMY_APP_CLOSE_ERROR = (
    "Nothing was closed: Dummy's app is the robots' to open and close. Use dummy_power (on=false "
    "parks him and closes it, on=true opens it and wakes him). If it froze, Tudor restarts it "
    "himself: say so, don't say it's back up.")


def _dummy_app(name: str) -> bool:
    if _DUMMY_APP_NAMES.search(name or ""):
        return True
    from apps import ALIASES, _norm
    return ALIASES.get(_norm(name or "")) == "dev.dummy.desktop"


def apps(action: str = "", name: str = "") -> str:
    if (str(action or "").strip().lower() == "close" and _robots is not None
            and _robots.dummy is not None and _dummy_app(str(name or ""))):
        return json.dumps({"error": DUMMY_APP_CLOSE_ERROR})
    if not _apps:
        return json.dumps({"error": "Apps aren't set up."})
    if _turn.get("redo") and str(action).lower() == "close" and not _SAYS_CLOSE.search(turn_text()):
        return json.dumps({"error": "He didn't ask to close anything: nothing was closed."})
    if _yes_to and _yes_to["tool"] == "apps" and _yes_to["args"]["action"] == action:
        name = _yes_to["args"]["name"]  # he said yes to this one; the model may repeat the misheard name
    raw = _apps.run(action, name)
    if meant := json.loads(raw).get("did_you_mean"):  # "yes" then opens (or closes) it, in code
        return _ask_first("apps", {"action": action, "name": meant}, f"Did you mean {meant}?")
    return raw


_whiteboard = None  # the whiteboard job (whiteboard.job.Whiteboard), set by main()


def set_whiteboard(job) -> None:
    global _whiteboard
    _whiteboard = job


def project_slug(name: str | None) -> str | None:
    """The desk project `name` means (its slug, or words that name it), None for General or one
    the desk doesn't have: the whiteboard files there rather than making a new project."""
    said = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    if not said or said == "general":
        return None
    if said in _desk_slugs:
        return said
    return known_project(str(name))


# QA 12 Dec (real Gemma): "what can Dummy see right now?" and "what does Dummy's camera show?"
# started a capture (6 of 9), which files a desk note. A turn that doesn't name the board gets none
_WB_NAMED = re.compile(r"\b(?:white\s?-?)?board\b", re.IGNORECASE)


def whiteboard(project: str | None = None) -> str:
    if _whiteboard is None:
        return json.dumps({"error": "Whiteboard capture is off."})
    said = _turn["text"]
    if said and not _WB_NAMED.search(said):
        return json.dumps({"error": "He didn't ask for the whiteboard, and a capture files it on "
                                    "the desk: answer without it. You can't see through Dummy's "
                                    "camera otherwise."})
    return _whiteboard.start(project_slug(project))


# "grab the whiteboard (for fifi)": Gemma skips tools for requests like this (the weather's
# follow-ups, agent.py's measurements), so it's forced. Only "whiteboard" counts: "the board" is
# as often a PCB. The verb must take the board itself ("read the whiteboard", "take a picture of
# the whiteboard"), so "file a task to clean the whiteboard" and "take the whiteboard down" aren't
# it, and bare get/take aren't verbs here. Not when it's a desk or reminder request ("remind me
# at 5 to read the whiteboard", "I need a new whiteboard"): those go on to desk_call. Not about
# the tablet ("show the last whiteboard"), nor the past ("what was on the whiteboard?": the
# history answers that).
_WB = r"white\s?-?board\b(?!\s*(?:markers?|pens?|eraser|cleaner|wipes?)\b)"
_WB_THE = r"(?:(?:the|my|that|this|our)\s+)?" + _WB
_WB_PHOTO_OF = r"(?:a|an|the)\s+(?:quick\s+)?(?:photo|picture|pic|snapshot|shot|image|copy)\s+of\s+"
_WHITEBOARD_ASK = re.compile(
    r"\b(?:grab|read|capture|scan|snap|save|file|transcribe|photograph|shoot|copy\s+down"
    r"|write\s+up|note\s+down)(?:\s+me)?\s+(?:" + _WB_PHOTO_OF + ")?" + _WB_THE
    + r"|\btake\s+(?:me\s+)?" + _WB_PHOTO_OF + _WB_THE
    + r"|\bwhat'?s\s+(?:on|written\s+on)\s+(?:the|my)\s+" + _WB, re.IGNORECASE)
_WHITEBOARD_NOT = re.compile(
    r"\b(?:tablet|show|put|send|was|were|did|remind(?:er|ers)?|tasks?|to-?dos?|buy|order|need"
    r"|new|bigger|another|clean(?:ing|ed)?|wipe|erase|replac(?:e|ed|ing)|tomorrow|tonight"
    r"|later)\b", re.IGNORECASE)
_FOR_PROJECT = re.compile(r"\b(?:for|under|into|in|to)\s+(?:the\s+|my\s+)?([\w-]+)", re.IGNORECASE)


def whiteboard_call(text: str) -> ForcedCall | None:
    if not _WHITEBOARD_ASK.search(text) or _WHITEBOARD_NOT.search(text):
        return None
    slug = next((s for m in _FOR_PROJECT.finditer(text) if (s := project_slug(m[1]))), None)
    slug = slug or known_project(text)
    if slug:
        return ForcedCall("whiteboard", {"project": slug}, pinned=("project",))
    return ForcedCall("whiteboard", {})


_presence = None  # the presence hub (presence.Hub), set by main()


def set_presence(hub) -> None:
    global _presence
    _presence = hub


# "i'm takin a break." / "I'm back": Gemma answered these without calling take_break (0/4 in a
# replay, live test 2026-12-04), so forced_call forces it. Anchored at the start: "don't take a
# break" and "what's a good break?" aren't one
_LEAD = r"^\W*(?:(?:ok(?:ay)?|alright|right|so|well)\W+)?"
_BREAK = re.compile(_LEAD + r"(?:i'?m\s+|i\s+am\s+|i'?ll\s+|gonna\s+|going\s+to\s+)*"
                    r"(?:(?:tak(?:e|ing|in))\s+a\s+(?:\w+\s+)?break\b"
                    r"|(?:lie|lay|lying|laying)\s+down\b|break\s+time\b)", re.I)
_BACK = re.compile(_LEAD + r"(?:i'?m|i\s+am)\s+back\b", re.I)


def take_break(on=True) -> str:
    if _presence is None:
        return json.dumps({"error": "Presence isn't running."})
    if isinstance(on, str):
        on = on.strip().lower() in ("true", "yes", "1", "on")
    on = bool(on)
    _presence.take_break(on)
    note = ("Break noted: no remarks or nudges until he's back." if on
            else "Welcome back noted: the hour starts now.")
    return json.dumps({"break": on, "note": note})


# How Appy talks: "banter" (default) or "focus". Kept here rather than in the system
# prompt, which must stay byte-for-byte the same all run (KV cache); every user message
# carries the mode in its stamp instead (see turn_stamp).
VALID_MODES = ("banter", "focus")
_mode = {"value": "banter"}


def current_mode() -> str:
    return _mode["value"]


def reset_mode() -> None:
    _mode["value"] = "banter"


def set_mode(mode: str) -> str:
    mode = str(mode).strip().lower()
    if mode not in VALID_MODES:
        return json.dumps({"error": f"Unknown mode: {mode}. Use banter or focus."})
    if mode == _mode["value"]:
        return json.dumps({"mode": mode, "note": f"Already in {mode.upper()} mode."})
    _mode["value"] = mode
    print(f"[mode -> {mode}] ", end="", flush=True)
    return json.dumps({"mode": mode, "note": f"Mode is now {mode.upper()}. Reply in {mode} mode."})


def pinned_expression() -> str | None:
    """The face every reply gets in the current mode, or None to let the model pick.
    The focused face is how Tudor can tell focus mode is on."""
    return "focused" if _mode["value"] == "focus" else None


def turn_stamp(now: str, day: str = "", place: str = "") -> str:
    """The tag that starts every user message: `[10:32 PM · FOCUS]`, or with the day
    `[10:32 PM · Thu 3 Dec 2026 · FOCUS]` so "Friday at 10" can be worked out, and with where
    Tudor is when the cameras know (`... · BANTER · at the workbench for 12 min]`)."""
    parts = [p for p in (now, day, current_mode().upper(), place) if p]
    return f"[{' \u00b7 '.join(parts)}]"


TOOL_MAP = {
    "get_weather": get_weather,
    "memory_read": memory_read,
    "memory_remember": memory_remember,
    "memory_forget": memory_forget,
    "desk_add": desk_add,
    "desk": desk,
    "set_mode": set_mode,
    "set_colors": set_colors,
    "take_break": take_break,
    "play_music": play_music,
    "music_control": music_control,
    "music_dislike": music_dislike,
    "music_playlist": music_playlist,
    "power_strip_status": power_strip_status,
    "power_strip_switch": power_strip_switch,
    "led_strip_status": led_strip_status,
    "led_strip_set": led_strip_set,
    "printer_status": printer_status,
    "printer_light": printer_light,
    "show_on_tablet": show_on_tablet,
    "send_screenshot": send_screenshot,
    "screenshots_panel": screenshots_panel,
    "look": look,
    "apps": apps,
    "claude_usage": claude_usage,
    "whiteboard": whiteboard,
    "dummy": dummy,
    "dummy_power": dummy_power,
    "robot_status": robot_status,
    "robot_chatty": robot_chatty,
    "fifi": fifi,
    "fifi_load": fifi_load,
}

# Words that make a message about the weather. "cold"/"hot"/"warm" only about outside ("is it
# cold out?", "how cold is it outside?": the one question answered without the tool, 10/10 in
# QA, 9 Dec), never alone ("my coffee's cold"); a jacket only to need or take ("where's my
# jacket?", "should i wear my jacket to the party" aren't weather); not a cloud backup.
_WEATHER_WORDS = re.compile(
    r"\b(weather|forecast|rain\w*|snow\w*|sunny|sunshine|"
    r"cloud(s|y)?(?!\s+(?:backup|storage|sync|drive|server|save|account|service))|overcast|"
    r"temperature|degrees|umbrella|storm\w*|fog\w*|humid\w*|drizzl\w*|thunder\w*|"
    r"wind|windy|hail|"
    r"(?:cold|warm|hot|chilly|freezing|icy)\s+(?:out|outside)(?!\s+of\b)|"
    r"how\s+(?:cold|warm|hot|chilly)\s+(?:is\s+it|it\s+is|will\s+it\s+(?:be|get))(?!\s+in\b)|"
    r"(?:need(?:\s+to\s+wear)?|take|bring)\s+(?:a\s+|an\s+|my\s+|the\s+)?(?:jacket|coat))\b",
    re.IGNORECASE,
)
# A weather word in a statement ("i'm seein a bit of snow actually", "the rain is so loud bro")
# isn't a weather question: QA 9 Dec, forced weather on 50/100 such messages. It's asked: a "?",
# or a question word or request at the start of a sentence ("whats the weather", "show me the
# weather and the current song"), but not "what a storm"
_CLAUSE_START = (r"(?:^|[.!?;,]\s*)\s*(?:(?:so|and|but|ok(?:ay)?|hey|yo|bro|also|btw|oh|well|then|"
                 r"by\s+the\s+way|h?appy)[,.!]?\s+)*")
_WEATHER_ASK = re.compile(
    r"\?|" + _CLAUSE_START + r"(?:how|how's|hows|what(?!\s+an?\b)|what's|whats|wats|will|is|isn't|are"
    r"|does|do|should|could|can|would|any|gonna|going\s+to|show|tell|check|give\s+me|get\s+me"
    r"|pull\s+up|bring\s+up|look\s+up)\b",
    re.IGNORECASE)
# A terse request: "weather", "weather tmr", "forecast for the weekend", "rain later"
_WEATHER_TERSE = re.compile(
    r"^\s*(?:(?:the\s+)?(?:weather|forecast)\b(?:\W+\w+){0,5}"
    r"|(?:rain|snow|wind|storm)\w*\s+(?:later|today|tonight|tomorrow|this\s+week|this\s+weekend))"
    r"[\s.!?]*$", re.IGNORECASE)
# The temperature of a thing on the bench isn't the weather ("what's the temperature of the bed?")
_BENCH_HEAT = re.compile(
    r"^(?!.*\b(?:weather|forecast|outside|out)\b)(?=.*\b(?:temperature|degrees|temp)\b)"
    r".*\b(?:bed|nozzle|hot\s*end|hotend|printer|print|filament|chamber|cpu|gpu|oven|soldering|iron"
    r"|resin|room|lab|in\s+here|enclosure)\b", re.IGNORECASE)
# Not the weather, whatever weather word is in it: a light ("set the leds to a snow white") or a
# sound to play ("put on some rain sounds"). Forcing the weather threw the right call away. "Light
# snow" is weather
_NOT_WEATHER = re.compile(
    r"\b(?:leds?|lights|light(?!\s+(?:snow(?!\s+white)|rain|drizzle|freezing|showers|hail|fog|wind)\b)|lamp"
    r"|(?:led|power)\s+strip|sounds?|playlist)\b", re.IGNORECASE)
# A bare follow-up after a weather answer, question mark or not ("and saturday", "wb in 2 days")
_WEATHER_FOLLOW_UP_LEAD = re.compile(r"^\s*(and|wb|what\s+about|how\s+about|same\s+for)\b",
                                     re.IGNORECASE)
# Appy's own last reply spoke about the weather (a greeting's seed: no get_weather call), and not
# about something else with a reading ("it's snowing, and the print's at 60%")
_SPOKE_WEATHER = re.compile(
    _WEATHER_WORDS.pattern + r"|\d\s*\u00b0|\b(?:chilly|freezing|frosty|(?:cold|warm|hot)\s+(?:one|out|outside"
    r"|day|night|morning|evening))\b", re.IGNORECASE)
_OTHER_READING = re.compile(r"\b(?:print\w*|nozzle|bed|filament|battery|cpu|gpu|usage)\b", re.IGNORECASE)
# Right after that, a message that is only a question back about it, with no weather word of its own
# ("what's it reading?", "is it that cold?", "and tomorrow?"), or that says it isn't so ("actually
# it's quite warm"): the model made up a temperature and a sky for these. Agreeing ("yeah it's
# cold") is small talk, and so is "how about tomorrow", an answer to something he offered
_HEAT = r"(?:cold|warm|hot|chilly|freezing|mild|cool)"
_WEATHER_ASK_BACK = re.compile(
    r"^\W*(?:(?:so|and|but|ok(?:ay)?|oh|hm+|wait|hey|well|really|actually|h?appy|bro)\b\W*)*(?:"
    r"what(?:'s|s|\s+is)\s+(?:it\s+(?:reading|showing|at|like)|the\s+(?:temp|reading))"
    r"|what\s+does\s+it\s+feel\s+like"
    rf"|how\s+(?:{_HEAT}|bad)(?:\s+(?:is\s+it|it\s+is|does\s+it\s+feel))?"
    rf"|is\s+it\s+(?:(?:still|really|actually|that|very|so|quite|pretty)\s+)*{_HEAT}"
    r"|is\s+it\s+(?:(?:still|really|actually)\s+)*that\s+bad"
    r"|(?:and|what\s+about|wb)\s+(?:(?:on|for)\s+)?(?:the\s+)?(?:later|tonight|tomorrow|weekend"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day)"
    r")(?:\s+(?:out|outside|out\s+there|right|now|today|exactly|then|actually))*\W*$", re.IGNORECASE)
_WEATHER_DISPUTE = re.compile(
    r"^(?=.*\b(?:actually|no|nah|not|isn't)\b|.*\b(?:warm|cold|hott|cool|mild)er\b)"
    r"\W*(?:(?:no|nah|but|well|hm+|oh|really|actually|bro)\b\W*)*(?:it's|its|it\s+is|it\s+isn't|it\s+feels)\s+"
    r"(?:(?:actually|not|really|that|quite|pretty|very|so|kinda|a\s+bit|much)\s+)*"
    rf"(?:{_HEAT}|(?:warm|cold|hott|cool|mild)er)"
    r"(?:\s+(?:out|outside|out\s+there|now|today|though|actually))*\W*$", re.IGNORECASE)
# Music words veto a time follow-up ("what's playin now?" after the weather) and a message with
# no weather word at all; a weather word wins ("show me the weather and the current song")
_MUSIC_TALK = re.compile(r"\b(play|playing|playin|song|songs|track|tracks|music|album)\b",
                         re.IGNORECASE)
# Time phrases that, shortly after a weather answer, mean "and the weather then?"
# A question about the print (live 2026-12-06: "how's the print looking now?" was answered "still
# paused" from memory, 15 s after it resumed). Not the light (printer_light) and not news he
# tells ("I just started a print")
_PRINT_QUESTION = re.compile(
    r"^(?!.*\b(lights?|lamp|leds?)\b)"
    # something to do, or a print still to be made, not how this one is going: the model's
    r"(?!.*\b(?:turn|switch|power|shut)\b.*\b(?:on|off|down)\b)"
    r"(?!.*\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:pause|stop|cancel|resume|print)\b)"
    r"(?!.*\b(?:should|do|can|could|would)\s+(?:i|we)\s+print\b)"
    r"(?=.*\b(print|printer|printing)\b)"
    r"(?:.*\?\s*$|\s*(how|how's|hows|what|what's|whats|is|are|has|did|when|check|status|any)\b)",
    re.IGNORECASE)
# "Which print are we talking about?" "the 3d printer bud": he answered "It's finished", made up
_WHICH_PRINT = re.compile(r"\bprint(?:er|s)?\b[^.!?]*\?", re.I)
_THE_PRINTER = re.compile(r"^\W*(?:(?:appy|on|the|my|3-?d|bambu|that|one)\b\W*)*(?:print|printer)\b(?:\W+\w+){0,2}\W*$", re.I)
_PRINT_FOLLOW_UP = re.compile(
    r"^\s*(and\s+)?(check( it| again)?|now|still|done( yet)?|is it done( yet)?|finished( yet)?|"
    r"how long( left)?|progress)\W*$", re.IGNORECASE)
_TIME_FOLLOW_UP = re.compile(
    r"\b(now|again|later|tonight|today|tomorrow|morning|afternoon|evening|night|noon|"
    r"weekend|week|then|hourly|hours?|days?|in \d+|at \d+|\d+\s*(h|hrs?|mins?|minutes?)|"
    r"(mon|tues|wednes|thurs|fri|satur|sun)day)\b",
    re.IGNORECASE,
)


# A clear request to forget something. Gemma answers these with "I've wiped that" and no
# tool call (live check: 0/9 runs; forced: 9/9), so they force memory_forget. A forced
# turn has to delete *something*, so this only matches a request addressed to Appy at the
# start of the message ("forget that ...", "Appy, can you forget my ..."), never a
# sentence that merely mentions forgetting ("I always forget my keys", "I don't remember
# the name"), and not "forget it" / "forget about it" / a bare "forget that". The fallback
# args are only used if the model still skips the call.
_FORGET = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|so|and|also|hey|well)[,.]?\s+)*(?:appy[,.:]?\s+)?"
    r"(?:please\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    r"i\s+(?:want|need)\s+you\s+to\s+)?"
    r"(?:forget|stop\s+remembering)\s+(?:that\s+|about\s+)?"
    r"(?P<what>(?!(?:about\s+)?(?:it|this|that)\b)\w.*)",
    re.IGNORECASE,
)
_FORGET_TRAILER = re.compile(r"(\s+(anymore|any more|please))?[\s.!?]*$", re.IGNORECASE)

# The lead-in of a request addressed to Appy: fillers, "Appy," (Whisper often writes
# "Happy"), "please" / "can you" / "let's".
_LEAD_WORDS = (r"(?:(?:ok(?:ay)?|so|and|also|hey|well|yo|nope|nah|no|btw|bud(?:dy)?|bro|fam|dude)[,.!]?\s+)*"
               r"(?:h?appy[,.:!]?\s+)?"
               r"(?:please\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?|let'?s\s+)?")
_LEAD = r"^\s*" + _LEAD_WORDS
# Clear requests to remember something. In focus mode Gemma answered "I've saved the UI
# bug to my memory." three times without calling memory_remember (seen live, 29 Nov), and
# each false claim in the history makes the next likelier, so these force the call.
# "remember it" / "note that please" (also at the end of a longer message) leave what to
# save to the model: the fact is in the conversation, not the message, so there's no
# fallback to make up. "remember that <fact>" falls back to the fact. Never matched: a
# sentence that only mentions remembering ("I don't remember", "do you remember my PSU?"),
# a question ("remember what my GPU is?", "Remember Footloose?"), reminiscing ("remember
# when…", "remember that time…"), a reminder ("remember to buy milk"), "note to self", and
# a bare "save it" (more often a song or a file than memory).
_REMEMBER_IT = re.compile(
    r"(?:^\s*|[.,;:!?]\s+|\b(?:and|also|so|btw|pls)\s+)"
    r"(?:(?:ok(?:ay)?|so|also|h?appy)[,.]?\s+)?"
    r"(?:please\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:(?:remember|note)\s+(?:it|this|that)(?:\s+down)?"
    r"|write\s+(?:it|this|that)\s+down"
    r"|make\s+a\s+note\s+of\s+(?:it|this|that)"
    r"|(?:add|save|put|write)\s+(?:it|this|that)\s+(?:to|in|into)\s+(?:your\s+)?memory)"
    r"(?:\s+(?:please|pls|bud|appy))?\s*(?:[.!?]*\s*$|,.*$)",
    re.IGNORECASE,
)
# (nor "remember anything about planned updates…?": a question, its "?" can get lost)
_NOT_A_FACT = (r"(?!(?:what|how|who|where|which|why|when|whether|if|time|to|me|it|this|that|down"
               r"|remember|any|anything|anythin|something|everything)\b|the\s+time\b)")
# At the start of the message, or "remember" at the start of a later sentence ("nice. remember
# that i love this song": QA 9 Dec, nothing saved 10/10 while Appy said it was). A later "note
# the test run…" is too often news for the journal
_REMEMBER_FACT = re.compile(
    r"(?:^\s*" + _LEAD_WORDS + r"(?:remember|note)|[.!,;:]\s+" + _LEAD_WORDS + r"remember)"
    r"\s+(?!to\s+self\b)"
    rf"(?:that\s+{_NOT_A_FACT}(?P<that>\w.*)|{_NOT_A_FACT}(?P<what>\w.*))",
    re.IGNORECASE,
)
# A fact that points at something ("i love this song", "i like it"): only the model knows what,
# so there's no fallback ("i like it" was saved verbatim to core)
_PRONOUN_FACT = re.compile(r"\b(?:it|this|that|these|those)\b", re.IGNORECASE)
# Something to remember that belongs on the desk (QA 9 Dec: 0/10 of each reached it): a part that
# broke or needs reprinting ("the sensor bracket broke"), or an event to come ("the meeting with
# my professor is on friday"). Not a fact about him ("i broke my arm when i was 12", "the exam
# went well"): that's memory
_DESK_PART = re.compile(
    r"\b(?:bracket|mount|servo|motor|sensor|gear|housing|enclosure|pcb|encoder|clamp|specs?|firmware"
    r"|wiring|nozzle|hot\s*end|extruder|print\s+bed)s?\b", re.IGNORECASE)
_DAMAGE = re.compile(r"\b(?:broke|broken|cracked|snapped|reprint\w*|needs?\s+(?:a\s+)?(?:new|fixing|replacing))\b",
                     re.IGNORECASE)
_EVENT_TO_COME = re.compile(
    r"^(?=.*\b(?:meeting|appointment|exam|deadline|interview|class|lecture|test|due|dentist|doctor)\b)"
    r".*\b(?:(?:is|'s|are)\s+(?:on|at|due|tomorrow|tonight|next|this)|tomorrow|tonight|next\s+week"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|the\s+\d+(?:st|nd|rd|th))\b", re.IGNORECASE)
# Besides _FACT_VERB, what makes "remember that …" a fact about him ("i'm allergic to peanuts",
# "i never drink coffee") rather than reminiscing ("lol, remember that guy from the meetup")
_FACT_MARK = re.compile(r"\b(?:am|don'?t|doesn'?t|can'?t|cannot|never|always|usually)\b|'m\b",
                        re.IGNORECASE)


# A clause about him or his people ("i told Appy about jazz", "my sister's name is ana")
_ABOUT_HIM = re.compile(r"^\s*(?:i|i'm|i've|i'd|i'll|my|we|we're|our|he|she|they|his|her|their)\b",
                        re.IGNORECASE)


# Something about him with no fact verb ("jazz puts me to sleep", "metal keeps me focused": report
# 4, nothing saved while Appy said it was, 6/8). Not reminiscing about someone or something
# ("that guy who sold me the servos", "that time you woke me up")
_ABOUT_ME = re.compile(r"\b(?:me|my|myself|mine)\b", re.IGNORECASE)
_REMINISCED = re.compile(r"^(?:guy|girl|dude|man|woman|kid|lady|person|time|day|night|party|video"
                         r"|meme|trip|place|thing|one|clip|photo|pic)\b", re.IGNORECASE)


def _states_fact(what: str) -> bool:
    return bool(_FACT_VERB.search(what) or _FACT_MARK.search(what) or _ABOUT_HIM.match(what)
                or (_ABOUT_ME.search(what) and not _REMINISCED.match(what)))


def _for_the_desk(content: str, noted: bool) -> bool:
    """Whether something to remember belongs on the desk: asked as a note ("note that the nozzle
    is 0.4", but "note that I like jazz" is about him), about a known project, a part that broke,
    or an event to come."""
    return ((noted and not _ABOUT_HIM.match(content)) or _names_project(content)
            or bool(_DESK_PART.search(content) and _DAMAGE.search(content))
            or bool(_EVENT_TO_COME.search(normalise_days(content))))
# Without "that", only something that reads as a fact counts ("remember my PSU is a Riden"),
# not a name ("Remember Footloose", "remember the Kenny Loggins song")
_FACT_VERB = re.compile(
    r"\b(?:is|are|was|were|has|have|had|uses?|likes?|loves?|hates?|lives?|works?|needs?"
    r"|wants?|prefers?|owns?|drives?|runs?|weighs?)\b|'(?:s|re|ve)\b",
    re.IGNORECASE,
)
# Clear requests to switch modes. In focus mode "chillax" got "Mode switched to banter." and
# "relax bud, you're still hanging on focused" got "I'm back in banter mode now.", with no
# set_mode call (seen live, 29 Nov; the second replayed against the model: 0/5). Only at the
# start of the message, followed by nothing, a filler ("bud", "please") or a new clause, so
# "focus on the sensors" or "I can't relax" never switch. "we're done" only on its own: "so
# we're done, right?" is a question.
_TO_BANTER = (r"relax|chill(?:\s+out)?|chillax|at\s+ease|loosen\s+up"
              r"|banter(?:\s+mode)?|normal\s+mode|back\s+to\s+(?:banter|normal)(?:\s+mode)?"
              r"|(?:go|switch|get|come)\s+(?:back\s+)?(?:to|into)\s+(?:banter|normal)(?:\s+mode)?")
_TO_FOCUS = (r"focus(?:\s+up|\s+mode)?|lock\s+(?:it\s+)?in|get\s+serious|back\s+to\s+focus"
             r"|(?:go|switch|get)\s+(?:back\s+)?(?:to|into)\s+focus(?:\s+mode)?")
_MODE_FILLER = r"(?:\s+(?:bud|buddy|man|dude|bro|appy|please|pls|now|mode|by\s+the\s+way))*"
_MODE = re.compile(
    _LEAD + rf"(?:you\s+(?:can|may)\s+)?(?:(?P<banter>{_TO_BANTER})|(?P<focus>{_TO_FOCUS}))" + _MODE_FILLER
    + r"\s*(?:[.!?]*\s*$|[,;.!]\s*(?P<rest>.*?)\s*$)",
    re.IGNORECASE,
)
_DONE = re.compile(_LEAD + r"we'?re\s+done" + _MODE_FILLER + r"[\s.!]*$", re.IGNORECASE)

# Clear music commands, addressed to Appy at the start of the message ("skip", "Appy,
# play my gym playlist", "can you turn it up"). Forced like weather, because Gemma tends
# to answer "skipped!" without calling anything. Matched against the whole message (after
# the same filler/"appy"/"can you" prefix as _FORGET), so a sentence that merely mentions
# music ("I was listening to music") or a game ("let's play chess") isn't forced. Controls
# are only forced while Riff is open, and the words that also mean something else in a
# conversation ("stop", "next", "go back", "what is this") only while music is playing.
# Whisper often writes "Appy" as "Happy" (seen live), so a leading "Happy" counts too.
_MUSIC_PREFIX = re.compile(
    # "yo bud, play me …" (live 20 Dec: nothing was forced, and the call was written as text)
    r"^\s*(?:(?:ok(?:ay)?|so|and|also|hey|well|yo|bud(?:dy)?|bro|dude)[,.!]?\s+)*(?:h?appy[,.:!]?\s+)?"
    r"(?:please\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?",
    re.IGNORECASE,
)
# "dark mode", "switch to light mode", "make yourself dark", "go dark", "back to auto". The whole
# message, and a bare "light" or "white" only where it can't be a lamp: "turn on the light", "make it
# white", "dark mode in VS Code" and "is there a dark mode?" aren't this
_COLOR_WORDS = {"dark": "dark", "black": "dark", "light": "light", "white": "light", "auto": "auto",
                "automatic": "auto"}
_COLOR = "dark|light|black|white|auto(?:matic)?"
_ITS_COLORS = r"(?:yourself|your\s+colou?rs?)"
_COLORS = re.compile(
    _MUSIC_PREFIX.pattern + r"(?:"
    rf"(?:(?:go|turn|switch|change|set|put|get)\s+(?:{_ITS_COLORS}\s+|it\s+)?)?(?:back\s+)?(?:(?:in)?to\s+|on\s+)?"
    r"(?:the\s+)?(?P<mode>dark|light|auto(?:matic)?)\s+(?:mode|colou?rs)(?:\s+on)?"
    rf"|(?:make|turn|set|change|switch|put)\s+{_ITS_COLORS}\s+(?:back\s+)?(?:(?:in)?to\s+|on\s+)?(?P<him>{_COLOR})"
    r"|(?:go|turn)\s+(?P<dark>dark|black)"
    r"|(?:(?:go|switch|change)\s+)?back\s+to\s+(?P<back>dark|light|auto(?:matic)?)"
    r"|(?:switch|change)\s+to\s+(?P<to>dark|light|auto(?:matic)?)"
    r"|(?:i\s+want\s+you\s+(?:to\s+be\s+|in\s+)?|be\s+|stay\s+)(?P<be>dark|light|black|white)(?:\s+mode)?(?:\s+from\s+now\s+on)?"
    r"|(?P<pick>(?:pick|choose)\s+your\s+(?:own\s+)?colou?rs?(?:\s+(?:by\s+)?yourself)?(?:\s+again)?"
    r"|(?:match|go\s+by)\s+(?:what(?:'s|\s+is|ever(?:'s|\s+is)?)\s+)?behind\s+you(?:\s+again)?)"
    r")" + _MODE_FILLER + r"[\s.!?]*$", re.IGNORECASE)


def colors_call(text: str) -> ForcedCall | None:
    """set_colors for a clear request to be dark, light or automatic."""
    if _backdrop is None or not (m := _COLORS.match(text)):
        return None
    colors = "auto" if m["pick"] else _COLOR_WORDS[m[m.lastgroup].lower()]
    return ForcedCall("set_colors", {"colors": colors})


# Small talk in front of a play request: "yeah that's nice. play chevelle the red" (live 23 Dec:
# nothing was forced, and he said it was playing with no call). The whole lead must be these words
# ("turn on the lamp. play X" is two asks), with punctuation or a yes/nah right before "play"
# ("nice play bro" isn't a request)
_CHAT = (r"(?:yeah|yea|yep|yup|yes|nah|nope|no|nice|cool|great|good|perfect|awesome|sweet|lol|haha+|hah|true|"
         r"fair(?:\s+enough)?|thanks|thank\s+you|thx|love\s+(?:it|that)|sounds\s+(?:good|great|nice)|"
         r"(?:that|it)(?:'s|\s+is|s)\s+(?:(?:really|pretty|so|very)\s+)?"
         r"(?:nice|cool|great|good|awesome|perfect|true|fair|fine|sweet|neat|ok(?:ay)?)|"
         r"ok(?:ay)?|alright|so|well|now|man|bro|dude|bud(?:dy)?|sir|appy|happy|actually|anyway)")
_CHAT_THEN_PLAY = re.compile(
    rf"^\s*(?:{_CHAT}[\s,.!\u2026]+)*"
    rf"(?:{_CHAT}\s*[,.!\u2026][\s,.!\u2026]*|(?:yeah|yea|yep|yup|yes|nah|nope|ok(?:ay)?|actually)"
    r"(?:\s+(?:man|bro|dude|bud(?:dy)?))?\s+)"
    r"(?=(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:play|put\s+on)\s)", re.IGNORECASE)
# What stays the model's behind small talk, where "yeah, play ..." is often an answer to Appy: a
# song only the talk before names, "play" that's no request, a second ask. Wide on purpose: a title
# caught here ("play time by pink floyd") is only not forced, as before
_CHAT_NOT_PLAIN = re.compile(
    r"^(?:(?:can|could)\s+you\s+)?(?:please\s+)?(?:play|put\s+on)\s+(?:me\s+)?(?:"
    r"(?:it|that|this|them|those|these|both|whatever|anything|one\s+of|"
    r"the\s+(?:one|first|second|third|last|other|same|next|previous))\b(?!')"
    r"|(?:is|isn't|was|wasn't|has|works?|buttons?|services?|store|time|testing|wise|stations?|dead|with)\b)"
    r"|[.!?;\u2026]\s+\S|,\s*(?:what|how|when|where|who|is|can|could|and|then|also)\b"
    r"|\b(?:and|then)\s+(?:then\s+|also\s+)?(?:turn|switch|set|make|dim|remind|add|open|close|show|tell|send|"
    r"start|stop|wake|skip|pause|check|what|how)\b", re.IGNORECASE)
# "you can play some music" (live 20 Dec: nothing was forced) is a request, but "you can play
# with Dummy" or "you can play dead" isn't: after it, only the music forms count, not a
# free-text song or artist
_YOU_CAN = re.compile(r"you\s+(?:can|could)\s+", re.IGNORECASE)
_PUNCT_TRAILER = re.compile(r"[\s.!?]*$")
# After a control, "please" may just follow ("skip please"); otherwise only a comma'd
# "please"/"thanks"/"appy" is dropped, so titles like "Happy", "Thanks" or "Please Please
# Please" keep their words
_POLITE_TRAILER = re.compile(r"\s+please$", re.IGNORECASE)
_COMMA_TRAILER = re.compile(r",\s*(?:please|thanks|appy)$", re.IGNORECASE)
_SONG = r"(?:the\s+)?(?:song|track|one|music|tune)"
# "I don't like this song": saved and skipped, only while something is playing
_DISLIKE_THIS = r"(?:i\s+(?:don'?t|do\s+not)\s+like|i\s+hate)\s+this\s+"
_DISLIKES = [
    (re.compile(rf"{_DISLIKE_THIS}(?:song|track)|never\s+play\s+this(?:\s+(?:song|track))?\s+again"), "song"),
    (re.compile(rf"{_DISLIKE_THIS}(?:artist|band|guy|singer)"), "artist"),
]
_THE_SONG = rf"(?:(?:this|that)\s+(?:song|track|one)|{_SONG})"
_IT = rf"(?:it|this|that|{_THE_SONG})"  # the song playing
# "what's this song called?": which song is on, in any words. Only the whole message counts, or his
# whole sentence for the hint (song_note). Live 31 Dec: "what's this song called?" and "the current
# one" got neither, and he twice named the song he'd started himself, minutes and songs before
_NOW = r"(?:right\s+now|rn|now|currently|at\s+the\s+moment|again|on\s+(?:spotify|riff|(?:your|the)\s+player))"
_NOUN = r"(?:song|track|tune|music)"
_THIS_SONG = rf"(?:this|that|the)\s+(?:current\s+)?{_NOUN}"
_IS = r"(?:'?s|\s+is|\s+was)"
_ON = r"(?:that(?:'?s|\s+is)\s+)?(?:currently\s+)?(?:playing|on)"
_WHAT_SONG = (
    rf"(?:(?:what|which){_IS}\s+(?:{_THIS_SONG}(?:\s+(?:called|named|{_ON}|(?:that\s+)?(?:you're"
    rf"|we're)\s+playing))?"
    rf"|(?:currently\s+|now\s+)?playing|(?:the\s+)?(?:name|title)\s+of\s+{_THIS_SONG}(?:\s+{_ON})?"
    rf"|the\s+{_NOUN}'?s?\s+(?:name|title))"
    rf"|(?:what|which)\s+{_NOUN}(?:{_IS}\s+(?:this|that|it|on|(?:currently\s+)?playing)|\s+(?:this"
    rf"|it)\s+is)"
    rf"|what\s+{_THIS_SONG}\s+is(?:\s+called)?"
    rf"|what(?:\s+{_NOUN})?\s+(?:(?:are\s+we|am\s+i|we're|i'm)\s+(?:listening\s+to|hearing)|(?:are\s+you"
    rf"|you're)\s+playing)"
    rf"|(?:the\s+)?(?:name|title)\s+of\s+{_THIS_SONG}(?:\s+{_ON})?|(?:the\s+)?{_NOUN}\s+(?:name|title)"
    rf"|(?:the\s+)?current\s+{_NOUN})"
    rf"(?:\s+{_NOW})?")
_THE_ONE_PLAYING = rf"the\s+(?:one|{_NOUN})\s+(?:that(?:'?s|\s+is)\s+)?(?:currently\s+)?playing(?:\s+{_NOW})?"
_ASK_LEAD = (r"(?:(?:wait|hmm+|oh+|ah|um|uh|no|nah|yeah|nice|cool|man|bro|dude|sir|actually|but"
             r"|i\s+(?:mean|meant|said))[,.!]*\s+)*"
             r"(?:(?:please\s+)?(?:tell|remind)\s+me\s+|do\s+you\s+know\s+|(?:any|got\s+any)\s+idea\s+)?")
_ASK_END = r"(?:,?\s+(?:h?appy|sir|boss|bro|man|dude|bud(?:dy)?|though))?"
# (pattern, action, when): "running" = Riff open, "playing" = music playing right now
_MUSIC_CONTROLS = [
    (re.compile(rf"pause(?:\s+(?:it|this|that|{_SONG}|the\s+music))?"), "pause", "running"),
    (re.compile(rf"stop\s+(?:{_SONG}|the\s+music|playing)|turn\s+off\s+the\s+music|(?:turn\s+)?(?:the\s+)?music\s+off"), "pause", "running"),
    (re.compile(r"stop(?:\s+(?:it|this|that))?"), "pause", "playing"),
    (re.compile(rf"(?:resume|unpause)(?:\s+(?:it|{_SONG}|playing))?"), "resume", "running"),
    (re.compile(r"play|play\s+(?:it|the\s+music)\s+again|keep\s+playing|play\s+(?:the\s+(?:music|song)|again)"), "resume", "running"),
    # from the start, only while music plays ("restart it" may be about something else
    # then); "play it again" alone stays a resume, and "replay that" may be "say that again"
    (re.compile(rf"restart(?:\s+{_IT})?|replay\s+{_THE_SONG}|(?:play|start)\s+{_IT}(?:\s+again)?\s+"
                rf"from\s+the\s+(?:start|beginning|top)|start\s+{_IT}\s+over"), "restart", "playing"),
    (re.compile(rf"(?:skip|next)\s+(?:{_SONG}|this\s+(?:song|track|one))|skip(?:\s+(?:it|this|that))?|"
                rf"(?:play|skip\s+to)\s+the\s+next\s+(?:song|track|one)"), "next", "running"),
    (re.compile(r"next"), "next", "playing"),
    (re.compile(r"previous(?:\s+(?:song|track|one))?|go\s+back\s+(?:a|one)(?:\s+(?:song|track))?|"
                r"last\s+(?:song|track)|play\s+the\s+(?:previous|last)\s+(?:song|track|one)"),
     "previous", "running"),
    (re.compile(r"go\s+back"), "previous", "playing"),
    (re.compile(r"turn\s+(?:it|this|the\s+music|the\s+volume)\s+up|turn\s+up\s+the\s+(?:music|volume)|"
                r"louder|volume\s+up"), "volume_up", "running"),
    (re.compile(r"turn\s+(?:it|this|the\s+music|the\s+volume)\s+down|turn\s+down\s+the\s+(?:music|volume)|"
                r"quieter|softer|volume\s+down"), "volume_down", "running"),
    (re.compile(rf"{_ASK_LEAD}(?:{_WHAT_SONG}|{_THE_ONE_PLAYING}|who(?:'s|\s+is)\s+singing(?:\s+{_NOW})?){_ASK_END}|"
                # the song before: the result names it too ("before")
                r"what\s+was\s+(?:playing|that\s+song|the\s+(?:last|previous)\s+(?:song|track)|the\s+song\s+before)"
                r"(?:\s+called)?(?:\s+(?:before(?:\s+(?:this|that|it))?|this|that)(?:\s+(?:one|song))?)?|"
                r"what\s+song\s+was\s+(?:that|playing)"), "now_playing", "running"),
    (re.compile(rf"(?:put\s+(?:it|this|that|(?:this\s+)?{_SONG})\s+on\s+repeat|repeat\s+(?:(?:this|that)\s+)?{_SONG}|"
                # (not "repeat that": what Appy just said)
                rf"loop\s+(?:it|this|that|(?:this\s+)?{_SONG}))"), "repeat_song", "running"),
    (re.compile(r"repeat\s+(?:the|this)\s+(?:playlist|album)|(?:put\s+)?(?:the\s+)?(?:playlist|album)\s+on\s+repeat"),
     "repeat_all", "running"),
    (re.compile(rf"stop\s+repeating(?:\s+(?:it|this|that|(?:this\s+)?{_SONG}))?|turn\s+(?:off|the)\s+repeat(?:\s+off)?|"
                r"repeat\s+off|no\s+more\s+repeat"), "repeat_off", "running"),
    (re.compile(r"what(?:'s|\s+is)\s+this|who(?:'s|\s+is)\s+this"), "now_playing", "playing"),
]
_PLAY_LIKED = re.compile(r"play\s+(?:my\s+)?(?:liked(?:\s+songs)?|likes|favou?rites)|"
                         r"play\s+(?:some\s+)?music|play\s+something|play\s+me\s+(?:a\s+song|something)")
# Tudor's taste picks (kind vibe): "play something heavy", "play music for soldering" are
# a vibe in any words (the model maps free words); "play some X music" and "put on
# something X" only when X is vibe words alone ("some Metallica songs" and "some Dark
# Tranquillity songs" are artists, "put on something warm" isn't music). Never a vibe: words
# that name one of his artists, or point at a source ("heavy by Metallica", "from OK
# Computer", "off the new album"): those are a song, an album or an artist.
_VIBE_ANY = re.compile(r"play\s+something\s+(?!(?:by|different|else|like)\b)(?P<x>.+)|"
                       r"(?:play|put\s+on)\s+(?:some\s+)?music\s+for\s+(?P<y>.+)")
_VIBE_NAMED = re.compile(r"(?:play|put\s+on)\s+some\s+(?P<x>.+?)\s+(?:music|songs|stuff|tunes)|"
                         r"put\s+on\s+something\s+(?P<y>.+)")
_VIBE_SOURCE = re.compile(r"\b(?:by|from|off|of)\b")
_PLAY_PLAYLIST = re.compile(r"play\s+(?:my|the)\s+(?P<x>.+?)\s+playlist")
_PLAY_ARTIST = re.compile(r"play\s+(?:(?:some\s+)?music\s+by|(?:a\s+)?songs?\s+by|"
                          r"something(?:\s+(?:different|else))?\s+by|some)\s+(?P<x>.+)")
# A change of song with no name: the model knows what's playing, a regex guess doesn't
# "another one from this album": a different song from the album of the one playing (seen
# live: the model made it a skip, which played what was queued instead)
_SAME_ALBUM = re.compile(r"(?:play\s+(?:me\s+)?)?(?:something\s+else|another(?:\s+(?:one|song|track))?|"
                         r"a\s+different\s+(?:one|song|track)|something)\s+(?:from|off|on)\s+"
                         r"(?:the\s+same|this|that)\s+album")
_VAGUE_CHANGE = re.compile(r"play\s+(?:something\s+(?:different|else)|"
                           r"(?:a\s+)?different\s+(?:one|song|track))")
# "play me X" is "play X" (but "play me something" alone stays a generic request)
_PLAY_ME = re.compile(r"play\s+me\s+(?!(?:a\s+song|something)$)")
_QUEUE = re.compile(r"(?:queue(?:\s+up)?\s+(?P<x>.+?)(?:\s+next)?|add\s+(?P<y>.+?)\s+to\s+(?:the|my)\s+queue)")
_PLAY_TRACK = re.compile(r"play\s+(?P<x>.+)")
# "play it", "play that one": a song only the model knows from what was just said (seen live:
# "play it" after Appy named Chasing Cars searched for "it" and played It's Been Awhile)
_POINTS_BACK = re.compile(r"play\s+(?:it|that|this|them|those|these)(?:\s+(?:one|song|track|tune)s?)?"
                          r"(?:\s+again)?(?:\s+on\s+the\s+tv)?(?:\s+for\s+me)?|"
                          r"play\s+the\s+(?:last|previous)\s+(?:song|track|one)\s+again|queue\s+(?:it|that|this)")
# "play" that's about a game or a part, not a song
_NOT_MUSIC = re.compile(
    r"^queue\s+(?:up\s+)?(?:the|my|a|another)\s+(?:next\s+)?(?:print|plate|print\s+job)$|^play\s+back\s+(?:what|that|this|it|the|my)\b|"
    r"^play\s+(?:the\s+(?:recording|time\s*-?\s*lapse)\b|it\s+by\s+ear$|a\s+prank\b)|"
    r"\bleds\b|\bled\s+(?:strip|lights?)\b|\blight\s+show\b|\btime\s*-?\s*lapse$|\bvideo$|"  # not Led Zeppelin
    r"\band\s+(?:then\s+)?(?:turn|switch|set|make|dim)\s|"  # a second request: the model does both
    r"\bgames?\b|\bwith\s+me\b|\bwith\s+you\b|\brole\b|\bpretend\b|devil'?s\s+advocate|\bchess\b|"
    r"\bcheckers\b|\bhangman\b|rock\s*,?\s*paper\s*,?\s*scissors|\btrivia\b|\b(?:twenty|20)\s+questions\b|"
    r"\briddles?\b|\bquiz\b|\bi\s+spy\b|\btic\s*-?\s*tac\s*-?\s*toe\b|\bcards\b|\bdumb\b|"
    r"^play\s+(?:a\s+|an\s+)?(?:round|around|along|it\s+cool|it\s+safe|nice|fair)\b"
)
# Playlist commands (music_playlist). Making one needs no player; adding or removing "this"
# means the song playing now, so only while a player is open, and only when he says
# "playlist" or names one of his (DJ.names_playlist): "add this to my shopping list / notes /
# calendar" is a task or a note for the model. "add this to my queue" is the queue, and the
# liked songs aren't a playlist.
_THIS = r"(?:this|it|that|this\s+(?:song|track|one)|the\s+(?:song|track))"
_PL_CREATE = re.compile(r"(?:make|create|build)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:new\s+)?"
                        r"(?:(?P<x>.+?)\s+playlist|playlist\s+(?:of|with|for)\s+(?P<y>.+))")
_PL_SAVE = re.compile(r"save\s+(?:this(?:\s+session)?|these(?:\s+songs)?|the\s+session|"
                      r"what\s+(?:we|i)(?:'ve|\s+have)?\s+(?:been\s+)?(?:listened\s+to|listening\s+to|played|heard))"
                      r"\s+(?:as|to|into)\s+(?:a\s+)?(?:new\s+)?playlist(?:\s+called\s+(?P<x>.+))?")
# "make this a playlist", "make a playlist of this", "turn these songs into a playlist"
_PL_SAVE_THIS = re.compile(r"(?:make|turn)\s+(?:this(?:\s+session)?|these(?:\s+songs)?)\s+(?:into\s+)?a\s+playlist|"
                           r"make\s+(?:me\s+)?a\s+playlist\s+(?:of|from|out\s+of|with)\s+"
                           r"(?:this(?:\s+session)?|these(?:\s+songs)?|what\s+(?:we|i)(?:'ve|\s+have)?\s+played)")
_PL_ADD = re.compile(rf"add\s+{_THIS}\s+to\s+(?:my\s+|the\s+)?(?P<x>.+?)(?:\s+playlist)?")
_PL_REMOVE = re.compile(rf"(?:remove|take|delete)\s+{_THIS}\s+(?:from|off|out\s+of)\s+"
                        rf"(?:my\s+|the\s+)?(?P<x>.+?)(?:\s+playlist)?")
_NOT_A_PLAYLIST = re.compile(r"queue|liked\s+songs|likes|favou?rites|library|a|(?:a\s+)?(?:play)?lists?")
_FILLER_WORDS = re.compile(r"^(?:(?:me|a|an|new)(?:\s+|$))+", re.IGNORECASE)


_SAYS_PLAYLIST = re.compile(r"\bplay\s*list\b")
# Not an edit of one of his playlists: a new one ("add this to a new playlist called X",
# "...to a new chill playlist", "...to my new one"), or a second request after it ("add this
# to my gym playlist and make me a chill one"); the model sorts those out
_NEW_PLAYLIST = re.compile(r"^(?:a\s+)?new$|^a\s+new\b|\bnew\s+(?:play\s*list|one)\b")
_SECOND_REQUEST = re.compile(r"\b(?:and|then)\s+(?:then\s+)?(?:also\s+)?(?:make|create|build|play|put|start|"
                             r"save|add|remove|take|delete|skip)\b")


def _playlist_call(command: str, riff_state: Callable[[], str],
                   names_playlist: Callable[[str], bool] = lambda words: False) -> "ForcedCall | None":
    low = command.lower()

    def said(m, group="x"):
        return command[m.start(group):m.end(group)].strip()

    if _PL_SAVE_THIS.fullmatch(low):
        return ForcedCall("music_playlist", {"action": "save_session"})
    if m := _PL_CREATE.fullmatch(low):
        vibe = _FILLER_WORDS.sub("", said(m, "x" if m.group("x") else "y"))  # "make me a playlist"
        return ForcedCall("music_playlist", {"action": "create", "vibe": vibe}) if vibe else None
    if m := _PL_SAVE.fullmatch(low):
        args = {"action": "save_session"}
        if m.group("x"):
            args["name"] = said(m)
        return ForcedCall("music_playlist", args)
    for pattern, action in ((_PL_ADD, "add"), (_PL_REMOVE, "remove")):
        if (m := pattern.fullmatch(low)) and not _NOT_A_PLAYLIST.fullmatch(m.group("x")):
            if _NEW_PLAYLIST.search(m.group("x")) or _SECOND_REQUEST.search(m.group("x")):
                return None
            # "add this to my shopping list / notes / calendar" is a task or a note, not a
            # playlist: forced only when he said "playlist" or named one of his
            if not (_SAYS_PLAYLIST.search(low) or names_playlist(said(m))):
                return None
            if riff_state() == "closed":
                return None
            # the action is clear from his words; seen live, the model called create for
            # an add (a second playlist of that name)
            return ForcedCall("music_playlist", {"action": action, "name": said(m)}, pinned=("action",))
    return None


def _vibe_words(command: str, low: str, names_artist: Callable[[str], bool]) -> str | None:
    """What Tudor said the music should be like, for a vibe request; else None."""
    for pattern, named in ((_VIBE_ANY, False), (_VIBE_NAMED, True)):
        if m := pattern.fullmatch(low):
            group = "x" if m.group("x") else "y"
            words = command[m.start(group):m.end(group)].strip()
            if _VIBE_SOURCE.search(words.lower()) or (named and not only_vibes(words)):
                return None
            return None if names_artist(words) else words
    return None


# HEARING-WORKAROUND(respeaker): while the mic hears music, only short commands count
# (not counting "hey Appy, can you": he must be named while music plays)
STRICT_MUSIC_MAX_WORDS = 8


def music_call(user_text: str, strict: bool = False,
               riff_state: Callable[[], str] = lambda: "playing",
               names_artist: Callable[[str], bool] = lambda words: False,
               names_playlist: Callable[[str], bool] = lambda words: False) -> "ForcedCall | None":
    """The music tool a clear command must call, or None. `riff_state()` ("closed",
    "paused", "playing") is only asked when a control matches; `names_artist(words)`
    (one of Tudor's artists?) only for what looks like a vibe; `names_playlist(words)` (one
    of his playlists?) only for "add this to X" / "remove this from X" without "playlist". `strict` (the mic hears
    the music) also requires a short message, so a sung lyric doesn't skip the song."""
    text = user_text.replace("’", "'").strip()
    head = _MUSIC_PREFIX.sub("", text, count=1)
    if (chat := _CHAT_THEN_PLAY.match(text)) and not re.match(r"(?:play|put)\s", head, re.IGNORECASE):
        if strict and len(text.split()) > STRICT_MUSIC_MAX_WORDS:  # HEARING-WORKAROUND(respeaker)
            return None
        asked = text[chat.end():]
        call = None if _CHAT_NOT_PLAIN.search(asked) else music_call(asked, strict, riff_state, names_artist,
                                                                     names_playlist)
        return call if call and call.name == "play_music" else None
    if you_can := _YOU_CAN.match(head):
        call = music_call(text[:len(text) - len(head)] + head[you_can.end():], strict, riff_state,
                          names_artist, names_playlist)
        free = call and call.name == "play_music" and (call.fallback_args or {}).get("kind") in ("track", "artist")
        return None if free else call
    rest = _PUNCT_TRAILER.sub("", head)
    if strict and len(rest.split()) > STRICT_MUSIC_MAX_WORDS:  # HEARING-WORKAROUND(respeaker)
        return None
    command = _PUNCT_TRAILER.sub("", _COMMA_TRAILER.sub("", rest))  # "play X" requests
    control = _POLITE_TRAILER.sub("", command).lower()  # "skip please"
    low = command.lower()
    state = None
    for pattern, target in _DISLIKES:
        if pattern.fullmatch(control):
            return ForcedCall("music_dislike", {"target": target}) if riff_state() == "playing" else None
    for pattern, action, when in _MUSIC_CONTROLS:
        if pattern.fullmatch(control):
            state = state or riff_state()
            if state == "playing" or (when == "running" and state != "closed"):
                return ForcedCall("music_control", {"action": action})
            return None
    if playlist := _playlist_call(command, riff_state, names_playlist):
        return playlist
    if _SAME_ALBUM.fullmatch(_POLITE_TRAILER.sub("", low)):
        return ForcedCall("play_music", {"kind": "same_album"})
    if _NOT_MUSIC.search(low):
        return None
    if m := _PLAY_ME.match(low):
        command = "play " + command[m.end():]
        low = command.lower()
    if _VAGUE_CHANGE.fullmatch(low) or _POINTS_BACK.fullmatch(_POLITE_TRAILER.sub("", low)):
        return None
    if _PLAY_LIKED.fullmatch(low):
        return ForcedCall("play_music", {"kind": "liked"})
    if vibe := _vibe_words(command, low, names_artist):
        return ForcedCall("play_music", {"query": vibe, "kind": "vibe"})
    for pattern, kind in ((_PLAY_PLAYLIST, "playlist"), (_PLAY_ARTIST, "artist")):
        if m := pattern.fullmatch(low):
            return ForcedCall("play_music", {"query": command[m.start("x"):m.end("x")], "kind": kind})
    if m := _QUEUE.fullmatch(low):
        group = "x" if m.group("x") else "y"
        query = command[m.start(group):m.end(group)]
        return ForcedCall("play_music", {"query": query, "kind": "track", "queue": True})
    if m := _PLAY_TRACK.fullmatch(low):
        return ForcedCall("play_music", {"query": command[m.start("x"):m.end("x")], "kind": "track"})
    return None


_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "a": 1}


# His day ends when he sleeps: until this hour, "tomorrow" still means the calendar today
DAY_STARTS_AT = 5
# How "tomorrow" gets typed and transcribed ("will it snow tommorow?", "an umbrella tmrw?")
_TOMORROW_TYPO = re.compile(r"\b(?:tomm?orr?ow|tomorrrow|tmrr?w|tmr|tmrow)\b", re.IGNORECASE)


def normalise_days(text: str) -> str:
    """`text` with typo'd and short forms of "tomorrow" spelled out."""
    return _TOMORROW_TYPO.sub("tomorrow", text)


def effective_today(now: datetime.datetime) -> datetime.date:
    """The day Tudor means by "today": before DAY_STARTS_AT he hasn't slept yet, so at 00:30
    on a Sunday it's still Saturday and his "tomorrow" is the Sunday (QA 9 Dec: "tomorrow"
    after midnight was a day late 30/30, and a hint in the stamp moved a reminder into `due`)."""
    return (now - datetime.timedelta(hours=DAY_STARTS_AT)).date()


def weather_day(user_text: str, now: datetime.date | None = None) -> int:
    """Best-effort `day` for get_weather (0 = the calendar today) from the user's words; 0 if
    unsure. `now` is the turn's datetime (after midnight "tomorrow" is the calendar today, see
    effective_today) or a plain date (counted as is); the current time if left out."""
    text = normalise_days(user_text.lower())
    now = now or datetime.datetime.now()
    timed = isinstance(now, datetime.datetime)
    today = effective_today(now) if timed else now
    shift = ((now.date() if timed else now) - today).days  # 1 after midnight, else 0
    if "day after tomorrow" in text:
        offset = 2
    elif "tomorrow" in text:
        offset = 1
    elif m := re.search(r"\bin (\d+|one|two|three|four|five|six|a) days?\b", text):
        n = m.group(1)
        offset = int(n) if n.isdigit() else _NUMBER_WORDS[n]
    elif (day := next((i for i, name in enumerate(_WEEKDAYS)
                       if re.search(rf"\b{name}\b", text)), None)) is not None:
        # a day's name is the next such day by the calendar: at Sat 00:30 "friday" is next week's
        offset = (day - (today.weekday() + shift)) % 7
        offset += 7 if offset == 0 and "next" in text else 0
        return offset
    elif re.search(r"\bweekend\b", text):  # its Saturday; on the Sunday, today
        weekday = (today.weekday() + shift) % 7
        return 0 if weekday == 6 else 5 - weekday
    else:
        offset = 0
    return max(0, offset - shift)


@dataclass(frozen=True)
class ForcedCall:
    """A tool the next turn must call. The model still gets to pick the arguments;
    `fallback_args` are used only if it skips the call anyway, except the `pinned` ones,
    which win over the model's (and then its missing ones are filled in from them too).
    None means there's nothing to fall back on (only the model knows the arguments): a
    skipped call then gets SKIPPED_FORCED_REPLY instead of an answer claiming it was done.
    `guess`: Tudor didn't ask, code only read the line as one (a spec said in passing); a model
    that skips it may be right, so its answer stands unless it claims the thing was filed."""

    name: str
    fallback_args: dict | None
    pinned: tuple[str, ...] = ()
    guess: bool = field(default=False, compare=False)

    def pins(self, args: dict) -> bool:
        """Whether the pinned args win over the model's `args` (its one call to this tool
        that round): only for a call about the same playlist, one it names as Tudor did (as
        playlist names compare) or not at all. "Chill Mix" is another request, left alone."""
        if not self.pinned:
            return False
        theirs, said = args.get("name"), self.fallback_args.get("name")
        if theirs in (None, "") or said in (None, ""):
            return True
        return plain_playlist_name(str(theirs)) == plain_playlist_name(str(said))

def parse_written_call(text: str, name: str, params: dict | None = None) -> dict | None:
    """The arguments of a call to `name` the model wrote out as text instead of making it
    ("desk_add(kind='spec', project='dummy', text='wrist servo: MG996R')", or one dict of
    arguments, JSON's true/false/null too; or in Gemma's own form, see `_brace_args`),
    wherever it is in `text`. None if there's no such call, it isn't a plain call with
    literal, named arguments (a quote broken by an apostrophe, a cut-off call), or the
    arguments don't fit `params` (the tool's JSON schema: only its properties, all its
    required ones). Nothing in `text` is ever run."""
    found = re.search(rf"(?<![\w.]){re.escape(name)}([({{])", text)
    if found and found[1] == "{":
        args = _brace_args(text, found.end() - 1, params)
        return args if args is not None and _fits(args, params) else None
    end = found and _closing_bracket(text, found.end() - 1)
    if not end:
        return _parse_loose_call(text, name, params)
    args = _call_args(text[found.start():end + 1])
    return args if args is not None and _fits(args, params) else None


_GEMMA_QUOTE = '<|"|>'  # the string delimiter of Gemma's own call format
_BRACE_KEY = re.compile(r"""\s*(?:([A-Za-z_]\w*)|"([A-Za-z_]\w*)"|'([A-Za-z_]\w*)'"""
                        r"""|<\|"\|>([A-Za-z_]\w*)<\|"\|>)\s*:\s*""")
# What may follow a quoted value: the end of the call, or the next key
_AFTER_VALUE = re.compile(r"""\s*(?:,\s*)?\}|\s*,""" + _BRACE_KEY.pattern)
_BRACE_SEP = re.compile(r"\s*([,}])")
_BRACE_END = re.compile(r"\s*\}")
_BARE_VALUE = re.compile(r"[^,{}\[\]\n]*")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}


def _brace_args(text: str, at: int, params: dict | None) -> dict | None:
    """The arguments of a call written in Gemma's own form, whose `{` is at `text[at]`:
    `desk_add{kind: 'reminder', text: "iron", prio: high}` (seen live unforced, QA 9 Dec),
    keys bare or quoted, values in ' or " quotes, Gemma's `<|"|>` tokens, or none (then
    true/false/null and numbers are read as such, unless `params` says it's a string). A
    quote only closes a value where the call ends or the next key starts, so "don't" is
    fine. None for anything else: a cut-off call, a list or object as a value, a repeated
    key, a bare value with a comma in it. Text after the closing `}` doesn't matter."""
    props = (params or {}).get("properties", {})
    args: dict = {}
    i = at + 1
    while key := _BRACE_KEY.match(text, i):
        name = next(g for g in key.groups() if g)
        value = _brace_value(text, key.end(), props.get(name) or {})
        if value is None or name in args:
            return None
        args[name], i = value
        sep = _BRACE_SEP.match(text, i)
        if not sep:
            return None
        i = sep.end()
        if sep[1] == "}":
            return args
    return args if args and _BRACE_END.match(text, i) else None  # "..., }"


def _brace_value(text: str, i: int, prop: dict) -> tuple | None:
    """(the value starting at `text[i]`, where it ends) in a `_brace_args` call, else None."""
    if text.startswith(_GEMMA_QUOTE, i):
        start = i + len(_GEMMA_QUOTE)
        close = text.find(_GEMMA_QUOTE, start)
        return None if close < 0 else (text[start:close], close + len(_GEMMA_QUOTE))
    if text[i:i + 1] in ("'", '"'):
        quote, out, j = text[i], [], i + 1
        while j < len(text):
            c = text[j]
            if c == "\\" and j + 1 < len(text):
                out.append(_ESCAPES.get(text[j + 1], text[j:j + 2]))  # "\d" stays "\d"
                j += 2
                continue
            if c == quote and _AFTER_VALUE.match(text, j + 1):
                return "".join(out), j + 1
            out.append(c)
            j += 1
        return None
    bare = _BARE_VALUE.match(text, i)
    raw = bare[0].strip()
    if not raw:
        return None
    if prop.get("type") != "string":
        if raw in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[raw], bare.end()
        if re.fullmatch(r"-?\d+", raw):
            return int(raw), bare.end()
        if re.fullmatch(r"-?\d+\.\d+", raw):
            return float(raw), bare.end()
    return raw, bare.end()


def _call_args(call_text: str) -> dict | None:
    """The literal, named arguments of `call_text` (one call, nothing else), else None."""
    try:
        try:
            tree = ast.parse(call_text, mode="eval")
        except SyntaxError:  # a real line break inside a string ("a: 1⏎b: 2")
            tree = ast.parse(_escape_string_newlines(call_text), mode="eval")
        call = _JsonNames().visit(tree.body)
        if not isinstance(call, ast.Call):
            return None
        if call.args:
            args = ast.literal_eval(call.args[0]) if len(call.args) == 1 and not call.keywords else None
        elif any(k.arg is None for k in call.keywords):
            return None
        else:
            args = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        return None
    if not isinstance(args, dict) or not args or not all(isinstance(k, str) for k in args):
        return None
    try:
        json.dumps(args)  # no sets, bytes or ... (the call is sent on as JSON)
    except (TypeError, ValueError):
        return None
    return args


def _fits(args: dict, params: dict | None) -> bool:
    """Only the schema's properties, all its required ones, and enum values from the enum."""
    if not params:
        return True
    props = params.get("properties", {})
    if not set(args) <= set(props) or not set(params.get("required", ())) <= set(args):
        return False
    return all("enum" not in props[k] or v in props[k]["enum"] for k, v in args.items())


def _actions(params: dict | None) -> list:
    return ((params or {}).get("properties", {}).get("action") or {}).get("enum") or []


# An expression tag that starts a line ("[neutral] play_music …"): the tag parser only takes
# the reply's first one
_LINE_TAG = re.compile(r"^\[[a-z]+\]\s*")


def _parse_loose_call(text: str, name: str, params: dict | None) -> dict | None:
    """A call to `name` written loosely (seen live from Gemma): `desk_done(query='x')` (the
    action in the name), or a line like `desk agenda`, `desk search project:dummy query:x`,
    `desk call: action:done, query: servo order`; for a tool without one, only `name key:value
    ...` (`play_music kind:vibe query:chill`, live 20 Dec). The arguments must fit `params`;
    None otherwise."""
    actions = _actions(params)
    if not (params or {}).get("properties"):
        return None
    named = actions and re.search(rf"(?<![\w.]){re.escape(name)}_(\w+)([({{])", text)
    if named:
        if named[1] not in actions:
            return None
        if named[2] == "{":
            args = _brace_args(text, named.end() - 1, params)
        else:
            end = _closing_bracket(text, named.end() - 1)
            args = end and _call_args(name + text[named.end() - 1:end + 1])
        if args is None or args.get("action", named[1]) != named[1]:
            return None
        args = {"action": named[1], **args}
        return args if _fits(args, params) else None
    # the first line that starts with the call, after any talk (review: a forced round is
    # read whole, and live 20 Dec the call was on its third line), an expression tag aside
    lines = (_LINE_TAG.sub("", line.strip(), count=1) for line in text.strip().splitlines())
    line = next((line for line in lines if re.match(rf"{re.escape(name)}\b", line)), "")
    loose = re.match(rf"{re.escape(name)}(?:\s+call\b)?\s*(?::\s*|\s+)(.*)$", line)
    if not loose:
        return None
    body, props = loose[1], list(params.get("properties", {}))
    keys = list(re.finditer(r"\b(" + "|".join(map(re.escape, props)) + r")\s*[:=]\s*", body))
    lead = (body[:keys[0].start()] if keys else body).strip(" ,;")
    args: dict = {}
    if lead:
        if lead not in actions:
            return None
        args["action"] = lead
    for i, key in enumerate(keys):
        value = body[key.end():keys[i + 1].start() if i + 1 < len(keys) else len(body)]
        value = value.strip(" ,;").strip("'\"")
        if not value or (params["properties"][key[1]].get("type", "string") != "string"):
            return None
        args[key[1]] = value
    return args if args and _fits(args, params) else None


def written_call_start(head: str, schemas: list[dict]):
    """Whether a reply starting with `head` is a tool call written out as text: the tool's
    name, False for a plain reply, None while it can't tell yet. `name(` and Gemma's own
    `name{` always are; for a tool with parameters also `name:`, `name call` and `name
    <param>:`, and with an action enum `name_<action>(` / `{` and `name <action>` (the loose
    forms `_parse_loose_call` reads)."""
    names = {t["function"]["name"]: t["function"].get("parameters") for t in schemas}
    if hit := next((n for n in names if head.startswith((n + "(", n + "{"))), None):
        return hit
    if any((n + "(").startswith(head) for n in names):
        return None
    word = re.match(r"[a-z][a-z0-9_]*", head)
    if not word:
        return False
    word = word[0]
    if len(word) == len(head):  # the first word is still coming
        return None if any(n.startswith(word) or word.startswith(n + "_") for n in names) else False
    rest = head[len(word):]
    if word in names and (names[word] or {}).get("properties"):
        if rest[0] != ":" and not rest[0].isspace():
            return False
        token = re.match(r"\s*([^\s,]+)([\s,])?", rest[1:] if rest[0] == ":" else rest)
        if not token or not token[2]:
            return None  # the next word is still coming
        params = names[word]
        key = r"(?:" + "|".join(map(re.escape, params.get("properties", {}))) + r")\s*[:=]"
        if re.match(key, token[1]):  # "desk action:done, ...", "desk: project=dummy, ..."
            return word
        if token[1].rstrip(":") not in ("call", *_actions(params)):
            return False
        if token[2] != ",":
            return word
        # "desk done, query: x" is a call, "desk done, nothing left" is prose
        after = (rest[1:] if rest[0] == ":" else rest)[token.end():]
        nxt = re.match(r"\s*([\w-]+)(\s*[:=]|[^\w:=-])", after)
        if not nxt:
            return None if re.fullmatch(r"\s*[\w-]*\s*", after) else False
        return word if re.match(key, nxt[1] + nxt[2].strip()) else False
    for n, params in names.items():
        if word.startswith(n + "_") and rest.startswith(("(", "{")):
            return n if word[len(n) + 1:] in _actions(params) else False
    return False


def _escape_string_newlines(text: str) -> str:
    """`text` with line breaks inside quoted strings written as \\n."""
    out, quote, i = [], None, 0
    while i < len(text):
        c = text[i]
        if quote and c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            quote = None if quote == c else (quote or c)
        out.append({"\n": "\\n", "\r": "\\r"}.get(c, c) if quote else c)
        i += 1
    return "".join(out)


class _JsonNames(ast.NodeTransformer):
    """true / false / null, written JSON-style inside a Python-looking call."""
    _VALUES = {"true": True, "false": False, "null": None}

    def visit_Name(self, node):
        if node.id in self._VALUES:
            return ast.copy_location(ast.Constant(self._VALUES[node.id]), node)
        return node


def _closing_bracket(text: str, start: int) -> int | None:
    """Where the bracket opened at `start` closes (brackets inside quotes don't count)."""
    depth, quote, i = 0, None, start
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


# Clear desk requests (tasks, reminders, projects). Gemma says "added!" / "skipped it!"
# without calling the tool, so these force it. Never matched: questions ("remind me what my
# PSU is?"), "I can't remember to eat" (not a request to Appy), "bring up the weather"
# (names no project), "close it" while the card is closed.
_NOT_ASKING = r"(?!(?:what|when|how|who|which|where|why|if|whether)\b)"
# "add this song to my list" / "remind me of that song" are music, not desk items
_MUSIC_WORD = r"(?!.*\b(?:songs?|tracks?|playlists?|albums?|artists?)\b)"
_DESK_ADD = re.compile(
    _LEAD + _MUSIC_WORD + r"(?:remind\s+me\s+(?:to|about|of|that)\s+" + _NOT_ASKING + r"\w"
    r"|remember\s+to\s+" + _NOT_ASKING + r"\w"
    r"|(?:don'?t|do\s+not)\s+let\s+me\s+forget\s+\w"
    r"|(?:add|put)\s+(?:a\s+|an\s+|another\s+)?(?:task|to-?do|reminder)\b"
    r"|(?:add|put)\s+\S.*\s(?:to|on)\s+(?:my|the)\s+(?:to-?do\s+)?(?:list|to-?dos?|tasks)\b)",
    re.IGNORECASE,
)
# Asked to add a spec ("add specs to fifi: …", "add to fifi spec that …", "put that in the spec",
# "update dummy's specs"): no guess, whatever the line holds
_DESK_ADD_SPEC = re.compile(
    r"\b(?:(?:add|put|note|write|log|file)\b[^?]*?\b(?:to|in|into|on|under)\s+(?:(?:the|its|her|his|my"
    r"|[\w-]+'s|[\w-]+)\s+)?spec(?:s|ification|ifications)?\b"
    r"|(?:add|put)\s+(?:(?:a|an|another|some|the|these|this|that|those|new|more)\s+)?"
    r"spec(?:s|ification|ifications)?\b"
    r"|update\s+(?:the\s+|[\w-]+'s\s+)?spec(?:s|ification|ifications)?\b)",
    re.IGNORECASE,
)
# ...unless he says what he'll do himself ("i'll add specs later", "i need to update the spec")
_OWN_PLAN = re.compile(r"\b(?:i|we|i'll|i'd|i'm|we'll|we'd|gonna|gotta|should|must|will|need\s+to"
                       r"|have\s+to|going\s+to)\b", re.IGNORECASE)

# A reminder with a time ("remind me in 20 minutes…", "in half an hour", "tomorrow at 9", "at
# 21:30"): the time is worked out here from the turn's clock and pinned. Left to Gemma, 44% got
# the right time ("in 2 hours" 1/10, "in 45 min" 0/10), and 9/50 were written out as text and
# never made (QA 9 Dec). Only for a request ("remind me…", "can you remind me…?", "in an hour,
# remind me…"), never a question or a "don't". A time it doesn't fully read ("friday at 10", "in
# the morning"), or a bare hour it can't place, is forced but not pinned: the model works it out.
_REMIND_ME = re.compile(r"\b(?:remind\s+me|set\s+(?:me\s+)?(?:a\s+)?reminder)\b(?![\s,]*"
                        r"(?:what|when|how|who|which|where|why|if|whether)\b)", re.IGNORECASE)
# What may come before "remind me" in a request (once the time in it is taken out)
_REMIND_LEAD = re.compile(
    r"^(?:.*?[.!?;]\s+)?\s*(?:(?:ok(?:ay)?|cool|nice|so|and|also|hey|well|yo|bro|fam|dude|btw|bud(?:dy)?"
    r"|alright|right|oh|h?appy)[,.!]?\s+)*[\s,]*(?P<polite>please\s+|(?:can|could|would|will)\s+you\s+"
    r"(?:please\s+)?)?$", re.IGNORECASE)
_COUNTS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
           "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
           "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "ninety": 90}
_COUNT = r"(?:\d+(?:\.\d+)?|" + "|".join(_COUNTS) + r")(?:[\s-]+five)?"
_UNIT = r"(?:m|mins?|minutes?|h|hrs?|hours?)"
_SPAN = rf"(?:half\s+an?\s+hour|{_COUNT}\s*{_UNIT}\b(?:\s+and\s+a\s+half)?)"
# "in 20 minutes", "in an hour and a half", "in 1 hour 30 minutes", "in 2h 15m"
_IN_DURATION = re.compile(rf"\bin\s+{_SPAN}(?:\s*(?:,\s*|and\s+)?{_SPAN})*", re.IGNORECASE)
_SPAN_PARTS = re.compile(
    r"\b(?:(?P<half>half\s+an?\s+hour)|(?P<n>\d+(?:\.\d+)?|" + "|".join(_COUNTS)
    + rf")(?:[\s-]+(?P<five>five))?\s*(?P<unit>{_UNIT})\b(?P<and_half>\s+and\s+a\s+half)?)",
    re.IGNORECASE)
_AT_CLOCK = re.compile(
    r"\bat\s+(?P<h>\d{1,2})(?:[:.](?P<m>[0-5]\d))?(?:\s*(?P<ampm>[ap])\.?m\b\.?)?"
    r"(?!\s*(?:%|°|degrees|percent|volts?|v\b|[:.]?\d|(?:or|-|to|and)\s*\d))",
    re.IGNORECASE)
_REMIND_DAY = re.compile(r"\b(?P<day>today|tonight|tomorrow)\b", re.IGNORECASE)
_DAY_PART = re.compile(r"\b(?:in\s+the\s+|this\s+)?(?P<part>morning|afternoon|evening|night)\b",
                       re.IGNORECASE)
# Dates the resolver doesn't work out: the model does
_OTHER_DATE = re.compile(
    r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|weekend|next\s+(?:week|month|year)"
    r"|day\s+after|yesterday|ago|\d+(?:st|nd|rd|th)|jan(?:uary)?|feb(?:ruary)?|march|april|june|july|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|noon|midnight|\d{4}-\d\d)\b",
    re.IGNORECASE)
# A time left over once the resolved one is taken out: it wasn't fully read ("…and in 20 to call mom")
_TIME_LEFT = re.compile(
    r"\b(?:in|at|by|for|until|till|around|before|after)\s+(?:\d|an?\s+(?:hour|min)|half\b)"
    rf"|\b\d+(?:[:.]\d\d)?\s*(?:{_UNIT}|am|pm|o'?clock)\b", re.IGNORECASE)
_REMINDER_TRIM = re.compile(
    r"^(?:\s|[,.!?]|\b(?:to|about|of|that|and|then|please|pls|bro|fam|yo|dude)\b)+"
    r"|(?:\s|[,.!?]|\b(?:please|pls|thanks|thank\s+you|bud|buddy|appy|ok|okay|bro|fam|dude)\b)+$",
    re.IGNORECASE)
# A bare hour ("at 3") is placed between these hours (07:00-23:59): "at 11" said at 21:30 is
# 23:00 tonight, "at 3" is 15:00 (left to the model, it saved 03:00 and said "3 PM", QA 9 Dec)
_AWAKE = range(7, 24)


def _clock_time(h: int, m: int, ampm: str | None, day: str | None, part: str | None,
                now: datetime.datetime) -> datetime.datetime | None:
    """The moment "at <h>:<m>" means, said at `now`; None if it isn't a time of day or it can't be
    placed. A bare hour 1-12 is the next such time between 07:00 and 23:59 ("at 3" said at
    21:30 is 15:00 tomorrow, "at 11" is 23:00 tonight)."""
    evening = part in ("evening", "night") or day == "tonight"
    bare = False
    if ampm:
        if not 1 <= h <= 12:
            return None
        hours = [h % 12 + (12 if ampm.lower() == "p" else 0)]
    elif h > 23:
        return None
    elif h >= 13 or h == 0:
        hours = [h]
    elif part == "afternoon":
        hours = [h if h == 12 else h + 12]
    elif evening:  # "tonight at 11"; "at 12 tonight", "at 2 tonight": after midnight
        hours = [h % 12 if h <= 4 or h == 12 else h + 12]
    elif part == "morning":
        hours = [h % 12]
    else:
        hours, bare = [h % 12, h % 12 + 12], True
    if day == "tomorrow":
        date = effective_today(now) + datetime.timedelta(days=1)
        hours = [x for x in hours if x in _AWAKE] if bare else hours
        return datetime.datetime.combine(date, datetime.time(min(hours), m)) if hours else None
    # today, tonight or no day: the next time it's that time (a bare hour: a waking one)
    if bare:
        hours = [x for x in hours if x in _AWAKE]
    when = min(datetime.datetime.combine(now.date() + datetime.timedelta(days=d), datetime.time(x, m))
               for d in (0, 1) for x in hours
               if datetime.datetime.combine(now.date() + datetime.timedelta(days=d),
                                            datetime.time(x, m)) > now)
    return when


def _minutes(span: str) -> float:
    """The minutes in a duration _IN_DURATION matched ("in 1 hour and 30 minutes": 90)."""
    total = 0.0
    for part in _SPAN_PARTS.finditer(span):
        if part["half"]:
            total += 30
            continue
        n = part["n"].lower()
        count = float(n) if n[0].isdigit() else _COUNTS[n] + (5 if part["five"] else 0)
        count += 0.5 if part["and_half"] else 0
        total += count * (60 if part["unit"].lower().startswith("h") else 1)
    return total


def reminder_call(text: str, now: datetime.datetime) -> ForcedCall | None:
    """desk_add for a request to be reminded ("remind me <when> to <what>"): with `remind`
    worked out and pinned for "in 20 minutes", "in an hour and a half", "in 2h 15m", "tomorrow
    at 9", "at 9 tomorrow", "at 21:30", "tonight at 11"; without (the model picks) for a time it
    can't place. None for no time at all (see _DESK_ADD), a question or a "don't"."""
    said = normalise_days(text)
    ask = _REMIND_ME.search(said)
    if not ask:
        return None
    durations, clocks = list(_IN_DURATION.finditer(said)), list(_AT_CLOCK.finditer(said))
    days, parts = list(_REMIND_DAY.finditer(said)), list(_DAY_PART.finditer(said))
    blanked = list(said)
    for found in durations + clocks + days + parts:
        blanked[found.start():found.end()] = " " * (found.end() - found.start())
    blank = "".join(blanked)
    lead = _REMIND_LEAD.match(blank[:ask.start()])
    if not lead or (said.rstrip().endswith("?") and not lead["polite"]):
        return None  # "did you remind me at 9?", "don't remind me…", "remember to remind me…"
    if not (durations or clocks or days or parts or _OTHER_DATE.search(said) or _TIME_LEFT.search(said)):
        return None
    unsure = ForcedCall("desk_add", None)
    if (_OTHER_DATE.search(said) or _TIME_LEFT.search(blank) or len(durations) + len(clocks) != 1
            or len(days) > 1 or len(parts) > 1):
        return unsure
    day = days[0]["day"].lower() if days else None
    part = parts[0]["part"].lower() if parts else None
    if durations:
        if day or part:
            return unsure
        # in real elapsed time: across a clock change "in 90 minutes" isn't 90 on the wall clock
        try:
            later = now.astimezone() + datetime.timedelta(minutes=_minutes(durations[0].group(0)))
            when = later.astimezone().replace(tzinfo=None)
        except (OverflowError, ValueError):  # past the year 9999
            return unsure
    else:
        c = clocks[0]
        when = _clock_time(int(c["h"]), int(c["m"] or 0), c["ampm"], day, part, now)
        if when is None:
            return unsure
    # what to be reminded of: the words after "remind me" (or before it) with the time taken out
    what = ""
    for side in (blank[ask.end():], blank[:ask.start()]):
        what = _REMINDER_TRIM.sub("", re.sub(r"\s+", " ", side)).strip()
        if what:
            break
    what = what[:1].upper() + what[1:] if what else "Reminder"
    return ForcedCall("desk_add", {"kind": "reminder", "remind": when.strftime("%Y-%m-%d %H:%M"),
                                   "text": what}, pinned=("remind", "kind"))


_SHOW = r"(?:show|bring\s+up|open\s+up|open|pull\s+up|display)\s+(?:me\s+)?"
# "what do I need to do" ends there (bar a filler): "...to do to flash the ESP32" isn't the
# agenda, and neither is "the list of songs"
_AGENDA_END = (r"(?:[\s,]+(?:then|now|next|today|tomorrow|this\s+week|please|pls|right\s+now"
               r"|bud|appy))*\s*\??[\s.!]*$")
_DESK_AGENDA = re.compile(
    _LEAD + r"(?:" + _SHOW + r"(?:my|the)\s+(?:to-?do\s+list|to-?dos?|tasks|list|agenda)\b(?!\s+of\b)"
    r"|what(?:'s|\s+is)\s+on\s+my\s+(?:plate|list|agenda|to-?do\s+list)"
    r"|what\s+(?:do\s+i|should\s+i)\s+(?:need|have)\s+to\s+(?:look\s+into|do)" + _AGENDA_END + ")",
    re.IGNORECASE,
)
_DESK_LEFT = re.compile(
    _LEAD + r"what(?:'s|\s+is|\s+else\s+is|\s+do\s+(?:you|we|i))\s+(?:still\s+)?(?:have\s+)?(?:still\s+)?"
    r"(?:left|to\s+do|unfinished)(?:\s+to\s+(?:do|fix|finish|build))?\s+(?:on|for|with|in)\s+(?:the\s+|my\s+)?"
    r"(?P<what>\w[\w' -]{0,40}?)(?:\s+(?:project|then|now|appy|bud|bro))*\s*[?.!]*\s*$", re.IGNORECASE)
_DESK_PROJECTS = re.compile(_LEAD + _SHOW + r"(?:my|the)\s+projects\b", re.IGNORECASE)
_DESK_OPEN = re.compile(_LEAD + _SHOW + r"(?P<what>\w.*)", re.IGNORECASE)
_DESK_CLOSE = re.compile(
    # "you can close projects", "closed the project tabs" (Whisper) got "I'll keep that in mind" (25 Dec)
    _LEAD + r"(?:you\s+can\s+)?(?:(?:closed?|hide|dismiss)\s+(?:it|this|that|the\s+(?:list|card|desk|tasks|project)"
    r"|(?:(?:the|my|all|those|these)\s+)*(?:projects|project\s+(?:tabs?|cards?|windows?)))"
    r"|put\s+(?:it|that)\s+away)(?:\s+(?:please|pls|bud|appy))?[.!]*\s*$",
    re.IGNORECASE,
)
_DESK_PARTS = (("spec", re.compile(r"\bspecs?\b", re.IGNORECASE)),
               ("tasks", re.compile(r"\b(?:tasks|to-?dos)\b", re.IGNORECASE)),
               ("journal", re.compile(r"\bjournal\b", re.IGNORECASE)),
               ("notes", re.compile(r"\bnotes\b", re.IGNORECASE)))


def named_part(text: str) -> str | None:
    """The one part of a desk project `text` names ("read the journal"), None for none or several."""
    named = [name for name, rx in _DESK_PARTS if rx.search(text)]
    return named[0] if len(named) == 1 else None


_DESK_FILLER_END = re.compile(r"(?:[\s.!?,]+(?:please|pls|bud|buddy|appy))*[\s.!?]*$", re.IGNORECASE)


def _open_call(what: str) -> ForcedCall | None:
    """"dummy", "Dummy's journal", "the fifi project": the remainder must be only a project
    reference (its name words, an optional part), or it isn't an open request."""
    what = _DESK_FILLER_END.sub("", what)
    part = None
    for name, rx in _DESK_PARTS:
        if (m := re.search(r"(?:'s|s')?\s+" + rx.pattern + r"$", what, re.IGNORECASE)):
            part, what = name, what[:m.start()]
            break
    words = [w for w in re.findall(r"[a-z0-9]+", what.lower()) if w not in ("s", "the", "my", "project")]
    if words == ["general"]:  # not a project, but on the desk ("open up general tasks")
        return ForcedCall("desk", {"action": "open", "project": "general", **({"part": part} if part else {})})
    slug = known_project(" ".join(words))
    if not words or slug is None or not set(words) <= _desk_matcher.get(slug, set()):
        # "the Mark II project": the name matcher knows its other spellings
        slug = desk_names.resolve(what, _desk_projects)[0] if re.search(r"\bproject\b", what, re.IGNORECASE) else None
    if not words or slug is None:
        return None
    return ForcedCall("desk", {"action": "open", "project": slug, **({"part": part} if part else {})})


# "note for fifi: ..." is a desk note, even for a project the desk doesn't have yet (it's
# made then): seen live with an empty desk, it went to memory as a fact
_DESK_NOTE = re.compile(
    _LEAD + r"(?:(?:make|take|add|write)\s+(?:a\s+)?)?note\s+(?P<prep>for|on|about)\s+"
    r"(?:the\s+)?(?P<name>\w[\w' -]{0,40}?)\s*:\s*(?P<body>\S.*?)\s*$", re.IGNORECASE | re.DOTALL)
# Not a project's name: "note for the record:", "note on my health:", "note about Tudor:"
# are facts for memory (review, 4 Dec)
_NOT_A_PROJECT = frozenset((
    "my", "his", "her", "their", "our", "your", "a", "an", "record", "future", "reference",
    "later", "now", "today", "tomorrow", "tonight", "me", "myself", "self", "tudor", "mom",
    "mum", "dad", "sister", "brother", "girlfriend", "boyfriend", "friend", "work", "school",
    "you", "yourself", "appy", "real", "this", "that", "it", "us", "everyone", "myself"))
# "note for Mia: she likes jazz": a note about a person, not a project
_ABOUT_SOMEONE = re.compile(r"(?:she|he|they|her|his|their|i|i'm|i've|my)\b", re.IGNORECASE)


def _project_named(words: str) -> str | None:
    """The desk project all of `words` name (its slug or keywords), else None."""
    said = [w for w in re.findall(r"[a-z0-9]+", words.lower()) if w not in ("the", "project", "s")]
    slug = known_project(" ".join(said))
    if not said or slug is None or not set(said) <= _desk_matcher.get(slug, set()) | {slug}:
        return None
    return slug


def _note_for_desk(prep: str, name: str, body: str = "") -> bool:
    """"note for X:" is a desk note when X is a project, or could be a new one: one or two
    words, "for"/"on" (not "about": "note about Mia" is about a person), not a word like
    "record" or "my"."""
    if _project_named(name):
        return True
    words = name.lower().split()
    return (prep.lower() in ("for", "on") and 1 <= len(words) <= 2
            and words[0].strip("'") not in _NOT_A_PROJECT and not _ABOUT_SOMEONE.match(body))
# "rename dummy tech to dummy", "change dummy tech's name to dummy"
_DESK_RENAME = re.compile(
    _LEAD + r"(?:rename\s+(?:the\s+)?(?P<old>.+?)(?:\s+project)?\s+(?:to|as|into)\s+(?P<new>.+?)"
    r"|change\s+(?:the\s+)?(?P<old2>.+?)(?:\s+project)?'s\s+name\s+to\s+(?P<new2>.+?))"
    r"\s*[?.!]*\s*$", re.IGNORECASE)


# "delete the fifi project", "get rid of project fifi": only with the word "project" and
# only a project's name besides ("delete the servo task from the dummy project" is an item)
_DESK_DELETE_PROJECT = re.compile(
    _LEAD + r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
    r"(?:delete|remove|get\s+rid\s+of|scrap|trash|drop)\s+(?:the\s+|my\s+)?"
    r"(?:project\s+(?P<a>.+?)|(?P<b>.+?)\s+project)"
    r"(?:[\s,]+(?:please|pls|thanks|thank\s+you|bud|buddy|appy))*\s*[?.!]*\s*$",
    re.IGNORECASE)


# "mark the servo order as done", "tick off the dentist", "cross the filament task off":
# seen live, Gemma filed "Servo order: done" as a new task instead
# The item: no comma, no verb or "when" ("check if the lamp is off", "Mark is done with his
# exam", "set a timer for when the pasta is done" all matched once: review, 4 Dec)
_DONE_ITEM = (r"(?!(?:if|whether|out|my\s+words)\b)"
              r"(?:(?!\b(?:is|are|was|were|has|have|had|just|i'm|it's|when|while"
              r"|and\s+(?:turn|switch|shut|call|put|set|then|see|tell|let|make))\b)[^,;?])+?")
_DESK_DONE = re.compile(
    _LEAD + r"(?:mark\s+(?P<a>" + _DONE_ITEM + r")\s+(?:as\s+)?(?:done|complete[d]?|finished)"
    r"|(?:tick|cross|check)\s+(?:off\s+(?P<b>" + _DONE_ITEM + r")|(?P<c>" + _DONE_ITEM
    + r")\s+off))"
    r"(?:\s+(?:on|from|off)?\s*(?:the|my)\s+(?:list|desk|to-?do(?: list)?))?"
    r"(?:[\s,]+(?:please|pls|thanks|thank\s+you|bud|buddy|appy))*\s*[.!]*\s*$",
    re.IGNORECASE)


def _done_query(what: str) -> str:
    """The item named in a done request, for desk search: no "the"/"my", no "task"."""
    what = re.sub(r"^(?:the|my)\s+", "", what.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+(?:task|reminder|item|one)$", "", what, flags=re.IGNORECASE).strip()


# (a bare "appy" stays: "Dummy Appy" may be the name; ", appy" is him talking to Appy)
_NAME_FILLER_END = re.compile(
    r"(?:[\s,]+(?:please|pls|thanks|thank\s+you|bud|buddy|now|instead|then|okay|ok)"
    r"|,\s*appy)*[\s.!?,]*$", re.IGNORECASE)


def _new_name(new: str) -> str | None:
    """The name in "...to dummy please" / "to just dummy" / "to Dummy for me"; None when it
    doesn't look like just a name ("dummy and add a task ...": the model reads that one)."""
    name = new.strip()
    for _ in range(3):  # "dummy for me please", "dummy now, thanks"
        name = _NAME_FILLER_END.sub("", name)
        name = re.sub(r"\s+for\s+me$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"^(?:just|simply)\s+", "", name, flags=re.IGNORECASE).strip(" \"'")
    if not name or "," in name or re.search(r"\band\b", name, re.IGNORECASE) or len(name.split()) > 4:
        return None
    return name


def _rename_call(old: str, new: str) -> ForcedCall | None:
    """The rename for a desk project named by all of `old`'s words, else None."""
    slug, name = _project_named(old), _new_name(new)
    if slug is None or name is None:
        return None
    return ForcedCall("desk", {"action": "rename", "project": slug, "text": name})


def desk_call(text: str, now: datetime.datetime | None = None) -> ForcedCall | None:
    """The forced desk call for a clear desk request (only while the desk is set up). `now`
    is the turn's time (for "remind me in 20 minutes"); the current time if left out."""
    if _desk is None:
        return None
    asking = text.rstrip().endswith("?")
    if reminder := reminder_call(text, now or datetime.datetime.now()):
        return reminder
    if _DESK_AGENDA.match(text):
        return ForcedCall("desk", {"action": "agenda"})
    if left := _DESK_LEFT.match(text):  # his tasks say, not his memory: it called finished work open
        name = left["what"].lower()
        slug = "appy" if name in ("you", "yourself") else desk_names.resolve(name, _desk_projects)[0]
        if slug and (slug in _desk_slugs or slug in {p.get("slug") for p in _desk_projects}):
            return ForcedCall("desk", {"action": "open", "project": slug, "part": "tasks"},
                              pinned=("action", "project", "part"))
    if _DESK_PROJECTS.match(text):
        return ForcedCall("desk", {"action": "projects"})
    note = _DESK_NOTE.match(text)
    if note and not asking and _note_for_desk(note["prep"], note["name"], note["body"]):
        # the args are plain: the fallback if the model only says "added" (seen live)
        # (only for a known project: "note for Monday: ..." mustn't make a project "Monday")
        slug = _project_named(note["name"])
        body = re.sub(r"(?:[\s,]+(?:please|pls|thanks|thank\s+you|bud|buddy))*[\s,]*$", "",
                      note["body"], flags=re.IGNORECASE)
        return ForcedCall("desk_add", {"kind": "note", "project": slug, "text": body}
                          if slug and body else None)
    if _DESK_ADD.match(text) and not asking:
        return ForcedCall("desk_add", None)
    if (spec := _DESK_ADD_SPEC.search(text)) and not asking \
            and not _OWN_PLAN.search(_SENTENCE_END.split(text[:spec.start()])[-1]):
        return ForcedCall("desk_add", None)
    if not asking and (done := _DESK_DONE.match(text)):
        what = _done_query(done.group("a") or done.group("b") or done.group("c") or "")
        if re.fullmatch(r"#?[a-z]-[0-9a-f]{3,}", what, re.IGNORECASE):
            return ForcedCall("desk", {"action": "done", "id": what.lstrip("#")})
        # (a short query matches inside other items: "is" in "dentist"; "the first one",
        # "both": the model knows which)
        if len(what) >= 3 and not re.fullmatch(
                r"(?:it|that|this|them|those|both|all(?: of them)?|everything|"
                r"(?:the\s+)?(?:first|second|third|last|other|top)(?:\s+one)?)", what, re.IGNORECASE):
            return ForcedCall("desk", {"action": "done", "query": what})
        return ForcedCall("desk", None)  # "mark it done": the model knows which
    if (renamed := _DESK_RENAME.match(text)) and (call := _rename_call(
            renamed.group("old") or renamed.group("old2"), renamed.group("new") or renamed.group("new2"))):
        return call
    if (gone := _DESK_DELETE_PROJECT.match(text)) and (slug := _project_named(gone["a"] or gone["b"])):
        return ForcedCall("desk", {"action": "delete_project", "project": slug})
    if (opened := _DESK_OPEN.match(text)) and (call := _open_call(opened.group("what"))):
        return call
    if _DESK_CLOSE.match(text) and _desk.is_open():
        return ForcedCall("desk", {"action": "close"})
    if (not asking and (fact := _REMEMBER_FACT.search(text))
            and _states_fact(fact.group("that") or fact.group("what"))
            and _names_project(fact.group("that") or fact.group("what"))):
        return ForcedCall("desk_add", None)
    return None


# Exact-looking values in a statement about a project are specs: they live in the desk. Bare
# small numbers ("3 times", "2 exams", "the 12th") don't count: a model number, a version, a
# dotted number, or a number with a unit does
_UNITS = (r"(?:V|A|mA|mAh|W|mm|cm|m|kg|g|GB|MB|TB|Hz|rpm|%|\u00b0|volts?|amps?)")
_EXACT_VALUE = re.compile(
    r"[A-Z]{2,}\d|\d+\.\d+|\b\d+(?:\.\d+)?\s?" + _UNITS + r"(?![A-Za-z])")
# A bare "v2" is a value only as a part's version ("runs v2 firmware", "uses v2 clamps", "the v2
# board"), not as the project's milestone (live 16 Dec: "...and v1 will be finished" was filed as
# a spec; "v1 of fifi", "fifi v1 needs a display", "before v2 ships" aren't specs either)
_PART_VERSION = re.compile(
    r"\b(?:a|an|the|its|her|his|their|uses?|using|runs?|running|with|on)\s+v\d+\s+"
    r"(?!(?:is|isn't|was|will|would|has|had|of|for|to|and|or|but|done|finished|ready|almost|nearly"
    r"|complete|completed|shipped|ships|out|soon|now|yet|when|once|after|before|by|then|though|too"
    r"|already|needs?)\b)[a-z]", re.IGNORECASE)
# A material or a part-style acronym is a spec value too ("the workbench clamp is printed in
# PETG": seen live, Gemma said "noted" and called nothing)
_MATERIAL = re.compile(
    r"\b(?:petg|pla\+?|abs|tpu|asa|nylon|polycarbonate|alumin(?:i)?um|steel|brass|copper"
    r"|carbon fib(?:er|re)|acrylic|plywood|mdf)\b", re.IGNORECASE)
# Capitals alone are emphasis ("fifi is HUGE now"): only a part's acronym counts
_ACRONYM = re.compile(r"\b(?:ESP|PCA|PSU|PCB|USB|LED|CNC|MCU|IMU|BMS|TFT|OLED|LCD|GPIO|UART|SPI"
                      r"|PWM|BLDC|ESC|RGB|SBC|SSD|HDD|RAM|CPU|GPU)\b")


def _spec_value(text: str) -> bool:
    return bool(_EXACT_VALUE.search(text) or _PART_VERSION.search(text) or _MATERIAL.search(text)
                or _ACRONYM.search(text))


# "have to wire it" is a chore, not a fact about the project ("has", "needs" stay facts)
_MODAL = re.compile(r"\b(?:have|has|had|needs?|wants?|got)\s+to\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+")


def _states_spec(text: str) -> bool:
    """A sentence that states something with an exact-looking value: its verb and its value in
    the same sentence (live 16 Dec: "have" from one, "is" from "waiting on parts is such a drag"
    and "v1" from another made a long remark a spec)."""
    return any(_FACT_VERB.search(_MODAL.sub(" ", s)) and _spec_value(s)
               for s in _SENTENCE_END.split(text))


_VOCATIVE = re.compile(r"^\s*(?:(?:hey|ok|okay|yo)\s+)?appy\b[,!.:]?\s*", re.IGNORECASE)
_APPY_SUBJECT = re.compile(r"^appy(?:'s)?\s+(?:is|runs|uses|has)\b|^appy's\b", re.IGNORECASE)
# Appy told his own build, as "you": "you're on jv4.3.4 now", "your model is Gemma 4" (live
# 11 Dec: "update. you are running on jv4.3.4 now." went to four failing desk changes, then
# "I've updated the version" with no call). Only a version-looking value after "you're on/at/
# running", or a build word after "your": "you're on fire", "you're 2 minutes late" aren't
_APPY_YOU = re.compile(
    r"^(?:(?:update|fyi|btw|so|ok(?:ay)?|heads\s+up)[.:,!]?\s+)*"
    r"(?:you(?:'re|\s+are)\s+(?:now\s+)?(?:running\s+(?:on\s+)?|on\s+|at\s+)(?:version\s+)?"
    r"[a-z]{0,2}\d+(?:\.\d+)+\b"
    r"|your\s+(?:version|build|model|release|context(?:\s+window)?)\s+is\s+(?=[^?]*\d))",
    re.IGNORECASE)
# A short line of the spec the desk card shows, by its key: "Version  jv4.3.3" (live 11 Dec,
# with Appy's spec open: "I've updated the version" and no call)
OPEN_SPEC_WORDS = 8
OPEN_SPEC_STATEMENT_WORDS = 10  # a spec line said to the open card, not naming its project
# A question with its "?" lost in speech-to-text ("what do I have to do to flash the ESP32 on
# dummy") is not a spec to file
_QUESTION_START = re.compile(
    r"^(?:what|how|why|when|where|which|who|whose|do|does|did|can|could|should|would|will"
    r"|is|are|was|were|has|have|isn't|aren't|wasn't|doesn't|didn't|can't|won't|hasn't"
    r"|tell me|explain|any idea|i wonder)\b", re.IGNORECASE)
# Filler in front of the question ("So what do I...", "Um, what's...")
_LEAD_FILLER = re.compile(
    r"^(?:(?:so|and|but|also|well|um+|uh+|hmm+|okay|ok|right|alright)\b[,.]?\s*)+",
    re.IGNORECASE)


def desk_spec_call(text: str) -> ForcedCall | None:
    """"Dummy's wrist servo is an MG996R now": a statement (not a question) that names a known
    project and holds an exact-looking value. The model picks the kind and the project."""
    if _desk is None or text.rstrip().endswith("?"):
        return None
    if _names_open_spec_line(text):
        return ForcedCall("desk_add", None, guess=True)
    # A leading "Hey Appy," is Tudor talking to Appy, not naming the appy project
    said = _VOCATIVE.sub("", text, count=1)
    # ("Appy is on 4.2" loses its "Appy" to the vocative strip, and is still a statement)
    asked = _LEAD_FILLER.sub("", said.lstrip(), count=1)
    if _QUESTION_START.match(asked) and not _APPY_SUBJECT.match(text.strip()):
        return None
    told_appy = "appy" in _desk_slugs and _APPY_YOU.match(said.strip())  # (its value: a digit)
    if not (told_appy or _states_spec(said)):
        return None
    # the project named, or the one whose spec the card shows: a short line then ("the display is
    # a 2.8 inch TFT"; "version jv4.3.4 is out, by the way, I tested it all evening" is talk)
    if not _names_project(text) and (getattr(_desk, "open_spec", lambda: None)() is None
                                     or len(said.split()) > OPEN_SPEC_STATEMENT_WORDS):
        return None
    return ForcedCall("desk_add", None, guess=True)


def _names_project(text: str) -> bool:
    """Whether a statement is about a known project. A leading "Hey Appy," is Tudor talking
    to Appy, not naming the appy project; and "appy" has no keywords (it's Appy's own name),
    so it counts only as the sentence's subject ("Appy is on 4.2", "Appy's overlay is
    40 MB") and "appy" is never read anywhere else."""
    said = _VOCATIVE.sub("", text, count=1)
    if known_project(said) is not None:
        return True
    return "appy" in _desk_slugs and (any(_APPY_SUBJECT.match(t.strip()) for t in (text, said))
                                      or bool(_APPY_YOU.match(said.strip())))


def _names_open_spec_line(text: str) -> bool:
    """A short message that starts with a key of the spec the desk card shows, then a value
    ("Version  jv4.3.3", "context window: 24k")."""
    spec = getattr(_desk, "open_spec", lambda: None)()
    if not spec or len(text.split()) > OPEN_SPEC_WORDS:
        return False
    said = text.strip().lower()
    for key in (str(k).strip().lower() for k in spec[1]):
        rest = said[len(key):] if key and said.startswith(key) else ""
        # then a value: a digit or an exact-looking one ("Model looks good" isn't)
        if re.match(r"\s*:\s*\S|\s+\S", rest) and (re.search(r"\d", rest) or _spec_value(rest)):
            return True
    return False


def forced_call(user_text: str, recent_tools: frozenset[str],
                strict_music: bool = False,
                now: datetime.datetime | None = None,
                last_reply: str = "") -> ForcedCall | None:
    """The call the next turn must make: memory_forget / memory_remember for a clear
    request to forget / remember something (only while memory is on), set_mode for a clear
    request to switch to the other mode, a music tool for a clear music command (only
    while the DJ is set up; `strict_music`: see music_call), get_weather for a clear
    weather question, claude_usage for an ask about the Claude usage (claude_watch.asks).
    None for a turn that also sends something to the smartboard or the tablet now (_SEND_AIMED,
    not in a clause for later), or names his screenshots now (_PANEL_NAMED, while screenshots are
    on): the model does all of it.

    Gemma often answers weather follow-ups from its earlier reply instead of calling the
    tool (no card, and for "in 3 hours" made-up or refused answers), whatever the
    prompt says: measured 0-1/4 calls. LM Studio's tool_choice="required" is only a
    hint too (ignored in ~40% of forced turns), so the agent falls back to making the
    call itself. `recent_tools` is Agent.recent_tools (the last few turns), so a
    "thanks!" in between doesn't break the follow-up. `now` is the turn's time, for reminder
    times and "tomorrow" after midnight: turn_time() (see new_turn) if left out. `last_reply` is
    what Appy said right before (Agent.last_reply), for a question back about its weather.
    """
    now = now or turn_time() or datetime.datetime.now()
    text = user_text.replace("\u2019", "'")
    if (answered := yes_call(text)) and _heard_question(last_reply):
        return answered
    if _SEND_AIMED.search(_said_for_now(text)):  # "...and put this on the smartboard": the model's
        return None
    if _screenshots is not None and _PANEL_NAMED.search(_said_for_now(text, _PANEL_VERB)):
        return None  # "...and open my screenshots": screenshots_panel, the model's
    if _claude is not None and _claude.asks(text):  # whole messages naming the Claude usage
        return ForcedCall("claude_usage", {})
    if _whiteboard is not None and (board := whiteboard_call(text)):  # before "file ..." desk routes
        return board
    if desk := desk_call(text, now):
        return desk
    if _memory is not None and (forget := _FORGET.match(text)):
        what = _FORGET_TRAILER.sub("", forget.group("what")).strip()
        return ForcedCall("memory_forget", {"slug": "core", "text": what})
    if (_memory is not None or _desk is not None) and (remember := remember_call(text)):
        return remember
    if _presence is not None and (_BREAK.match(text) or _BACK.match(text)):
        return ForcedCall("take_break", {"on": bool(_BREAK.match(text))})
    if (mode := _MODE.match(text)) or _DONE.match(text):
        target = "banter" if not mode or mode.group("banter") else "focus"
        rest = mode and mode.group("rest")
        # A forced round offers one tool: what the rest asks for ("chill, play some lofi")
        # mustn't be lost to the switch
        if rest and (other := forced_call(rest, recent_tools, strict_music, now, last_reply)):
            return other
        if target != _mode["value"]:
            return ForcedCall("set_mode", {"mode": target})
    if colors := colors_call(text):
        return colors
    if robot := robot_call(text):
        return robot
    if strip := strip_call(text) or led_call(text, recent_tools):
        return strip
    if _TURN_IT.match(text) and recent_tools & _LED_TOOLS and not recent_tools & _MUSIC_TOOLS:
        return None  # the LEDs he was just on about, not the music's volume
    if _dj is not None and (music := music_call(user_text, strict=strict_music,
                                                riff_state=_dj.riff_state,
                                                names_artist=getattr(_dj, "names_artist",
                                                                     lambda words: False),
                                                names_playlist=getattr(_dj, "names_playlist",
                                                                       lambda words: False))):
        return music
    if _printer is not None and (_PRINT_QUESTION.search(text) or (
            "printer_status" in recent_tools and _PRINT_FOLLOW_UP.match(text)) or (
            _WHICH_PRINT.search(last_reply) and _THE_PRINTER.match(text))):
        return ForcedCall("printer_status", {})
    if (looking := look_call(text, recent_tools)) or (looking := apps_call(text)):
        return looking
    if weather := weather_call(text, recent_tools, now, last_reply):
        return weather
    return desk_spec_call(text)


# A remark about the song playing that doesn't name it ("that's my jam", "this slaps", "love this
# song"). The auto-DJ's songs never reach the conversation, so without song_note the model names an
# older one or makes one up. "Track" and a bare "jam" only in praise: a PCB has tracks, a printer
# jams. "That song by ..." / "that song you ..." is another song
_PRAISE_END = r"(?=\s*(?:[,.!?\u2026]|$|(?:h?appy|man|bro|dude|though|right|lol)\b))"
_SONG_REMARK = re.compile(
    r"\b(?:this|the)\s+(?:song|tune)\b(?!\s+(?:by|from|called|named|you|i|we)\b)"
    r"|\bthat\s+(?:song|tune)\b(?!\s+(?:by|from|called|named|you|i|we)\b)"
    r"|\bthis\s+(?:band|singer|artist|album|solo|chorus|riff)\b|\bthat\s+(?:solo|chorus|riff)\b"
    r"|\b(?:this|that|it)(?:'?s|\s+is)\s+(?:(?:such|really|totally|absolutely|still)\s+)*"
    r"(?:my\s+(?:(?:absolute|favou?rite)\s+)?(?:jam|song|tune|track|anthem)"
    r"|an?\s+(?:(?:absolute|total|real|certified|great|good|nice)\s+)*(?:banger|bop|tune|song|anthem))" + _PRAISE_END +
    r"|\bthis\s+(?:one\s+)?(?:(?:really|always|absolutely|still)\s+)?"
    r"(?:slaps|bangs|goes\s+(?:so\s+)?hard)" + _PRAISE_END +
    r"|\b(?:what\s+an?\s+(?:\w+\s+)?|(?:great|good|nice|awesome|sick|love\s+this|like\s+this)\s+)"
    r"(?:song|tune|track|banger)" + _PRAISE_END +
    r"|\bwho(?:'?s|\s+is)\s+(?:this|that)\s+by\b|\bwho\s+sings\s+(?:this|that|it)\b",
    re.IGNORECASE)
# Forced, these act on the song playing or name it in their result
MUSIC_CALLS = frozenset({"play_music", "music_control", "music_dislike", "music_playlist"})
# A question whose answer is the song on, in more words than forced_call takes, and the short
# answers that point at it ("the current one", "what about now?"): the hint is all these get
_SONG_ASKED = re.compile(
    rf"\b(?:{_WHAT_SONG}|{_THE_ONE_PLAYING})(?=\s*(?:[,.!?\u2026]|$|(?:h?appy|sir|bro|man|and|because"
    rf"|cause)\b))"
    rf"|\bwho(?:'?s|\s+is)\s+(?:{_THIS_SONG}|it)\s+by\b|\bwho(?:'?s|\s+is)\s+(?:the\s+(?:artist|singer"
    rf"|band)|playing)\s*(?:{_NOW})?\W*$"
    rf"|\bwho(?:\s+is|'s)?\s+(?:sings|singing|plays|playing)\s+(?:this|that|it|{_THIS_SONG})\b"
    r"|\b(?:what|which)\s+(?:band|artist|singer|album)\s+(?:is|was)\s+(?:this|that|it)\b"
    r"|\bwhat(?:'?s|\s+is)\s+(?:(?:this|that)(?:\s+one)?|it)\s+called(?=\s*(?:[,.!?\u2026]|$))"
    r"|\bsame\s+song\b"
    r"|\bwhat(?:'?s|\s+is)\s+(?:this|that)\s+you(?:'re\s+playing|\s+put\s+on)\b"
    r"|\b(?:like|love|dig)\s+(?:this|it)[,.!]*\s+what(?:'?s|\s+is)\s+(?:this|it)\b"
    rf"|^\W*{_ASK_LEAD}(?:(?:and|what\s+about|how\s+about)\s+)*(?:the\s+current(?:\s+one)?|this\s+one"
    rf"|the\s+one\s+(?:that(?:'?s|\s+is)\s+)?on(?:\s+{_NOW})?"
    rf"|(?:what|which)(?:'?s|\s+one(?:'?s|\s+is))\s+(?:this|on|it|the\s+title)(?:\s+(?:one|{_NOW}))?)\W*$"
    r"|^\W*(?:and|(?:and\s+)?(?:what|how)\s+about)\s+(?:right\s+)?now\W*$"
    r"|\bwhat(?:\s+song)?\s+(?:did|have)\s+you\s+(?:just\s+)?(?:put|got)\s+on\b|\bis\s+this\s+still\b",
    re.IGNORECASE)


def song_note(user_text: str, force: ForcedCall | None = None) -> str:
    """The hint for a turn that talks about the song playing, or asks which it is, without naming
    it: its title and artist, looked up now. "" for any other turn, and when `force` is a music
    tool. With nothing playing: "" for a remark, and for a question that nothing is. Given along
    rather than a forced music_control: it can only look, never change the music. Agent.run_turn
    takes a hint out of the history again: the song goes stale."""
    if _dj is None or (force and force.name in MUSIC_CALLS):
        return ""
    text = user_text.replace("\u2019", "'")
    asked = bool(_SONG_ASKED.search(text))
    if not (asked or _SONG_REMARK.search(text)):
        return ""
    try:
        now = json.loads(_dj.music_control("now_playing"))
    except Exception as exc:  # never lets the music break a turn
        print(f"[music] couldn't look at the song playing: {type(exc).__name__}: {exc}", flush=True)
        return ""
    if asked and "error" in now:
        return (f"[Looked up for you: {now['error']} If he asks about the song that's on: nothing is, "
                "so don't name an earlier one as if it were.]")
    if now.get("state") != "playing" and not asked or not now.get("title"):
        return ""
    song = f"{now['title']} by {now['artist']}" if now.get("artist") else now["title"]
    on = "Playing right now" if now.get("state") == "playing" else "On the player, paused"
    return (f"[{on}, looked up for you (Tudor didn't say it): {song}. If he means the song "
            "that's on, it's this one, not an earlier one. A remark about it is no request: leave the "
            "music as it is unless he asks.]")


# "leds off", "can you turn the lamp on?": the whole message, on or off and nothing else. With the
# wrong history Gemma says it's done and calls nothing (live 22 Dec 2026). Anything more ("in 10
# minutes", "red", "and the lamp"), "lights off" (which ones?) and other outlets are the model's
_LEDS = r"(?:the\s+|my\s+)?(?:leds|led\s+(?:strip|lights))"
_LAMP = r"(?:the\s+|my\s+)?(?:desk\s+)?lamp"
_STRIP_ON_OFF = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|hey|yo|h?appy|please|(?P<ask>(?:can|could|would|will)\s+you))[,.!]?\s+)*"
    rf"(?:(?:turn|switch)\s+(?P<on1>on|off)\s+(?P<what1>{_LEDS}|{_LAMP})"
    rf"|(?:(?:turn|switch)\s+)?(?P<what2>{_LEDS}|{_LAMP})\s+(?P<on2>on|off))"
    r"(?:,?\s*(?:please|thanks|appy))?\s*(?P<end>[.!?]*)\s*$", re.IGNORECASE)
_TURN_IT = re.compile(r"^\W*(?:(?:can|could)\s+you\s+)?turn\s+(?:it|this|that)\s+(?:up|down)\b", re.IGNORECASE)
_LED_TOOLS = frozenset({"led_strip_set", "led_strip_status"})
_MUSIC_TOOLS = frozenset({"music_control", "play_music"})


def strip_call(text: str) -> ForcedCall | None:
    """led_strip_set / power_strip_switch for a plain "LEDs off" or "lamp on" (_STRIP_ON_OFF)."""
    m = _STRIP_ON_OFF.match(text)
    if not m or ("?" in m["end"] and not m["ask"]):  # "leds on?" asks how they are
        return None
    on = (m["on1"] or m["on2"]).lower() == "on"
    if "lamp" not in (m["what1"] or m["what2"]).lower():
        return ForcedCall("led_strip_set", {"on": on}, pinned=("on",)) if _led_strip is not None else None
    if _power_strip is None or "lamp" not in getattr(_power_strip, "names", ()):
        return None
    return ForcedCall("power_strip_switch", {"outlet": "lamp", "on": on}, pinned=("outlet", "on"))


# "leds 60%", "make the lights a bit warmer", and right after a light change "60%", "70% warmth",
# "a bit cooler": the whole message again, one setting and nothing else. "Lights" is the LEDs here,
# as the lamp only goes on and off
_LED_ASK = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|hey|yo|h?appy|please|and|now|(?P<ask>(?:can|could|would|will)\s+you))[,.!]?\s+)*"
    r"(?:(?P<verb>make|set|put|turn|change|bring|dim|brighten)\s+)?"
    rf"(?:(?:(?P<leds>{_LEDS}|(?:the\s+|my\s+)?lights)|(?P<it>it|them|that|this))\b\s*)?"
    r"(?:(?:the\s+)?(?P<kind>(?:colou?r\s+)?temperature|warmth|brightness)\s+)?"
    r"(?:(?:up|down)\s+(?=to\b))?(?:(?:to|at)\s+)?"
    r"(?:(?P<percent>\d{1,3})\s*(?:%|percent\b)(?:\s*(?P<of>warm|warmth|cool|cold|brightness))?"
    r"|(?:(?:just\s+)?(?:an?\s+(?:(?:tiny|little|small)\s+)?(?:bit|touch|tad)|a\s+little|slightly)\s*)?"
    r"(?P<change>warmer|cooler|colder|dimmer|darker|brighter)"
    r"|(?P<bit>an?\s+(?:(?:tiny|little|small)\s+)?(?:bit|touch|tad)|a\s+little|slightly)"
    r"|(?P<look>[a-z]+)(?P<white>\s+white)?)"
    r"(?:,?\s*(?:please|thanks|appy|now))?\s*(?P<end>[.!?]*)\s*$", re.IGNORECASE)
_LED_CHANGES = {"colder": "cooler", "darker": "dimmer", "dim": "dimmer", "brighten": "brighter"}


def led_call(text: str, recent_tools: frozenset[str]) -> ForcedCall | None:
    """led_strip_set for a clear light command (_LED_ASK), or for a short follow-up to a light
    change. A follow-up that could be about anything ("60%", "make it red") counts only when the
    turn right before changed the LEDs and did nothing else; one in the words of light ("a bit
    cooler", "50% warm") also after a "thanks", while no other tool was called since."""
    if _led_strip is None or not (m := _LED_ASK.match(text)) or ("?" in m["end"] and not m["ask"]):
        return None
    verb, percent, change = (m["verb"] or "").lower(), m["percent"], (m["change"] or "").lower()
    dims = verb in ("dim", "brighten")
    kind = (m["of"] or m["kind"] or "").lower()
    if percent:
        value = int(percent)
        if kind in ("", "brightness"):
            args = {"brightness": value} if 1 <= value <= 100 else None
        else:  # the warmth in %, "temperature" too: the more, the warmer
            tint = getattr(_led_strip, "tint", lambda warmth: None)
            white = tint(100 - value if kind in ("cool", "cold") else value) if value <= 100 else None
            args = {"white": white} if white else None
    elif change:
        args = None if dims else {"change": _LED_CHANGES.get(change, change)}
    elif m["bit"]:  # "dim them a bit"
        args = {"change": _LED_CHANGES[verb]} if dims and (m["leds"] or m["it"]) else None
    else:  # a tint or a colour of the strip's own; alone, "cool" is just an answer
        look = m["look"].lower()
        args = None
        if not dims and not kind and (m["leds"] or (verb and m["it"])):
            if look in getattr(_led_strip, "whites", ()):
                args = {"white": look}
            elif look in getattr(_led_strip, "colors", ()) and not m["white"]:
                args = {"color": look}
    if args is None:
        return None
    if m["leds"]:
        return ForcedCall("led_strip_set", args, pinned=tuple(args))
    bare = "color" in args or m["look"] or (percent and not kind)
    before = _turn["tools_before"] if bare else _turn["last_tools"]
    if not ("led_strip_set" in recent_tools and "led_strip_set" in before and _LED_TOOLS.issuperset(before)):
        return None
    # A bare "60%" after "50% warm" may mean the warmth: the model picks what it's of
    return ForcedCall("led_strip_set", args, pinned=() if percent and not kind else tuple(args))


def remember_call(text: str) -> ForcedCall | None:
    """memory_remember for a clear request to remember a fact about him, anywhere in the message;
    desk_add (the model picks the kind) when it's desk stuff (see _for_the_desk). Each only while
    its tool is there. Not reminiscing: "remember that <someone/something>" needs a fact."""
    remember_it = _REMEMBER_IT.search(text)
    fact = None if remember_it or text.rstrip().endswith("?") else _REMEMBER_FACT.search(text)
    what = fact and (fact.group("that") or fact.group("what"))
    if not remember_it and not (fact and _states_fact(what)):
        return None
    if remember_it:  # "the sensor bracket broke… note that please": the whole message
        content, asked = text, remember_it.group(0)
    else:
        content, asked = what, text[fact.start():fact.start("that" if fact.group("that") else "what")]
    # "note that…", "write that down" ("note for Mia: …", "note on my health: …" are about people)
    noted = bool(re.search(r"\b(?:note|write)\s+(?:that|this|it)\b|\bmake\s+a\s+note\b", asked,
                           re.IGNORECASE))
    if what and _PRONOUN_FACT.search(what):  # "note on this: it's broken": the model knows
        call = ForcedCall("memory_remember", None)
    elif _desk is not None and _for_the_desk(content, noted):
        return ForcedCall("desk_add", None)
    else:
        call = ForcedCall("memory_remember", _remember_args(_FORGET_TRAILER.sub("", what).strip())
                          if what else None)
    return call if _memory is not None else None


# What a dislike is of, when it's music ("i hate country music", "songs by creed")
_MUSIC_WORD = re.compile(
    r"\b(?:music|songs?|tracks?|bands?|albums?|artists?|genres?|playlists?|singers?|rappers?|jazz"
    r"|rock|metal|country|pop|rap|hip[- ]?hop|techno|edm|house|dubstep|trance|classical|opera"
    r"|reggae|reggaeton|punk|blues|folk|k-?pop|trap|drill|lo-?fi|r&b|disco|emo|grunge|ska)\b",
    re.IGNORECASE)


def _remember_args(fact: str) -> dict:
    """The fallback for "remember that <fact>". A music dislike goes to the DJ's note ("music"):
    report 4, Gemma skipped the call for "i hate country music" 8/8, and the fallback filed it
    in core, which the DJ doesn't read. Anything else, a dislike that may not be music ("i hate
    mondays", an artist the DJ doesn't know) included, falls back to the fact, to core, as
    before: with no fallback, "i hate nickelback" was lost 2/8 (QA, retried and skipped again),
    and when the model makes the call itself it picks the note."""
    if lead := music_note.DISLIKE_SENTENCE.match(fact):
        what = fact[lead.end():]
        names = getattr(_dj, "names_artist", None)
        if _MUSIC_WORD.search(what) or re.search(r"\sby\s", what, re.IGNORECASE) or (
                names is not None and names(what.strip(" .!"))):
            return {"text": fact, "slug": music_note.SLUG}
    return {"text": fact}


# "look at this": Gemma skips tools for follow-ups and asides (12 Dec measurements in agent.py),
# so the obvious phrasings are forced like the weather. Only asks, at the start of a clause he's
# saying to Appy: "I'm looking at this bug" or "don't look" take no screenshot (anti-goal: none
# nobody asked for)
_SCREEN_LEAD = (r"^\W*(?:(?:ok(?:ay)?|so|hey|yo|oh|well|alright|appy|bro|dude|buddy|bud|man|quick)\W+)*"
                r"(?:(?:can|could|would|will)\s+(?:you|ya|u)\s+|please\s+|pls\s+|go\s+(?:ahead\s+(?:and\s+)?)?"
                r"|come\s+(?:and\s+|n\s+)?)*")
_SCREEN_END = r"[\s,.!?]*(?:(?:appy|bud|buddy|man|dude|bro|please|pls|for\s+me|real\s+quick)[\s,.!?]*)*$"
_THIS_ONE = r"(?:this|that|it|here|these)"
_THIS_THING = (r"(?:\s+(?:one|page|code|design|layout|ui|error|bug|diagram|output|thing|graph|chart|picture"
               r"|photo|image|message|email|video|website|site))?")
_A_SCREEN = (r"(?:(?:my|the|this|your|both|all(?:\s+my)?)\s+)?(?:screens?|monitors?|displays?|desktop"
             r"|laptop(?:\s+screen)?|window)")
# The ask is the whole sentence, or a clause of its own followed by more after a comma ("look at
# this, the build failed again"); "look at it later", "take a look at it tomorrow" and "look at
# that, it's snowing" aren't now, or aren't the screen
_LOOK_ASK = re.compile(
    _SCREEN_LEAD + r"(?:(?:take|have|get|grab)\s+a\s+(?:quick\s+|little\s+)?(?:look|peek|glance|gander)"
    r"(?:\s+at\s+(?:" + _THIS_ONE + "|" + _A_SCREEN + r"))?"
    r"|(?:look|peek|glance)\s+(?:at\s+)?(?:" + _THIS_ONE + _THIS_THING + "|" + _A_SCREEN + r")"
    r"|check\s+" + _THIS_ONE + r"\s+out|check\s+out\s+(?:" + _THIS_ONE + _THIS_THING + "|" + _A_SCREEN + r"))"
    r"(?:" + _SCREEN_END + r"|\s*[,;:!?.]+\s*\S.*$)", re.IGNORECASE)
_LOOK_LATER = re.compile(
    r"\b(?:later|tomorrow|tonight|sometime|someday|eventually|in\s+a\s+(?:bit|sec|second|minute|min|while)"
    r"|next\s+(?:week|time)|(?:this|in\s+the)\s+(?:morning|afternoon|evening)|after\s+(?:work|lunch|dinner)"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|weekend)\b"
    r"|\b(?:snow\w*|rain\w*|outside|the\s+sky|sunset|sunrise)\b", re.IGNORECASE)
_LOOK_SCREEN_QUESTION = re.compile(
    _SCREEN_LEAD + r"(?:what(?:'s|\s+is)\s+on\s+(?:my|the)\s+(?:screens?|monitors?)"
    r"|(?:can|do)\s+you\s+see\s+(?:(?:my|the)\s+(?:screens?|monitors?)|this|that)"
    r"|what\s+am\s+i\s+looking\s+at)" + _SCREEN_END, re.IGNORECASE)
# The same words can be about the song playing: only forced while no music plays
_LOOK_THIS_QUESTION = re.compile(
    _SCREEN_LEAD + r"(?:what\s+(?:do|d)\s+(?:you|ya|u)\s+think\s+(?:of|about)\s+" + _THIS_ONE
    + r"(?:\s+(?:one|screen|page|window|code|design|layout|ui|error|diagram|output))?"
    r"|thoughts\s+on\s+(?:this|that)|how\s+does\s+(?:this|that|it)\s+look)" + _SCREEN_END,
    re.IGNORECASE)
_LOOK_NOT = re.compile(r"\b(?:songs?|tracks?|tunes?|music|album|playlist|weather|forecast)\b", re.IGNORECASE)
# A follow-up to a look, only on the turn right after it (the last tool called was the look);
# the bare ones ("try again", "now") only when the look was all that turn did
_LOOK_AGAIN = re.compile(
    _SCREEN_LEAD + r"(?:look\s+again|another\s+look|try\s+again|again|(?:and\s+|what\s+about\s+|how\s+about\s+)?now"
    r"|(?:what|how)\s+about\s+(?:this|now)(?:\s+one)?)" + _SCREEN_END, re.IGNORECASE)
_LOOK_AGAIN_BARE = re.compile(
    _SCREEN_LEAD + r"(?:try\s+again|again|(?:and\s+|what\s+about\s+|how\s+about\s+)?now)" + _SCREEN_END,
    re.IGNORECASE)
_BOTH_SCREENS = re.compile(r"\b(?:both|all)\b.*\b(?:screens|monitors|displays)\b|\b(?:screens|monitors|displays)\b",
                           re.IGNORECASE)
_A_WINDOW = re.compile(r"\bwindow\b", re.IGNORECASE)


# "look at this and send it over to the tablet" (live 13 Dec): Gemma called only
# show_on_tablet("last_look"), which sent the 12:10 screenshot at 13:39. show_on_tablet takes the
# new look itself for a turn that asks to look now, anywhere in the sentence (the forced route above
# is anchored to a sentence that's only the ask), or names the screen as it is now. Not "the last
# screenshot", "the one from earlier", nor an ask for later
_TABLET_LOOK_ASK = re.compile(
    r"\b(?:(?:take|have|get|grab)\s+(?:a|another)\s+(?:quick\s+|little\s+|new\s+|fresh\s+)?"
    r"(?:look|peek|glance|gander)\b"
    r"|(?:look|peek|glance)\s+(?:at\s+)?(?:this|that|it|here|these|my|the|both|all)\b"
    r"|check\s+(?:this|that|it)\s+out|check\s+out\s+(?:this|that|my|the)\b"
    r"|(?:take|grab|snap|get|make)\s+(?:a\s+|another\s+)?(?:new\s+|fresh\s+|quick\s+)?"
    r"(?:screenshot|screen\s?shot|screen\s?grab|screen\s?cap|snapshot)"
    r"|screenshot\s+(?:this|that|it|my|the)\b"
    r"|what(?:'s|\s+is)\s+on\s+(?:my|the)\s+(?:screens?|monitors?)"
    r"|what\s+i(?:'m|\s+am)\s+(?:looking\s+at|seeing|working\s+on)"
    r"|\b(?:my|this|both|all(?:\s+my)?)\s+(?:screens?|monitors?|displays?|desktop|window)\b(?!\s*(?:shot|grab|cap)))",
    re.IGNORECASE)
# Words for what's in front of him, which mean a new look only when the kept one is stale ("send
# this to the tablet"); "send it over again" re-sends the kept one
_TABLET_THIS = re.compile(r"\b(?:this|these|here|right\s+now|the\s+screens?\b(?!\s*(?:shot|grab|cap)))",
                          re.IGNORECASE)
_TABLET_EARLIER = re.compile(
    r"\b(?:(?:last|previous|earlier|old(?:er)?|other)\s+(?:one|screenshot|screen\s?shot|shot|look"
    r"|picture|image|capture|snapshot)|(?:from|taken|sent)\s+(?:earlier|before|yesterday|this\s+morning)"
    r"|you\s+(?:took|sent|had)|the\s+one\s+from)\b", re.IGNORECASE)
_TABLET_AGAIN = re.compile(r"\b(?:again|re-?send|once\s+more)\b", re.IGNORECASE)
_LOOKISH = re.compile(r"\b(?:look|peek|glance|check\s+out|screenshot|picture|photo|see)\b", re.IGNORECASE)
# QA 13 Dec: "put the screenshot on the tablet so I can look at it" took a new screenshot in place of
# the one he meant. Tudor looking at it there isn't an ask for a look: the verb is dropped, what he
# looks at stays ("so I can look at my screen there" still means now). Asked too: "can I look at it"
_TUDOR_LOOKS = re.compile(
    r"\b(?:(?:i|we)(?:'ll|'d(?:\s+like\s+to)?|'m\s+(?:going\s+to|gonna)|\s+(?:can|could|will|may|might|wanna"
    r"|want\s+to|need\s+to|would(?:\s+like\s+to)?|am\s+(?:going\s+to|gonna)))|let\s+(?:me|us)|for\s+(?:me|us)\s+to"
    r"|(?:can|could|may|should)\s+(?:i|we))\s+"
    r"(?:(?:have|take|get)\s+a\s+(?:quick\s+|good\s+|proper\s+|closer\s+)?)?(?:look|peek|glance|check)\b",
    re.IGNORECASE)
# The screenshot he names ("put the screenshot of the arm on the tablet") is the kept one
_TABLET_KEPT = re.compile(r"\b(?:the|that)\s+(?:screenshot|screen\s?shot|picture|image|snapshot)\b",
                          re.IGNORECASE)


def tablet_look_wanted(text: str, stale: bool) -> str | None:
    """For show_on_tablet("last_look") with no look yet this turn: "look" when the turn means the
    screen as it is now, so a new screenshot is taken first; "robot" when it asks to look at Dummy
    or fifi, which a screenshot can't show; None to send the kept one. `stale`: the kept one is
    older than tablet.hub.STALE_AFTER_S, or there's none."""
    text = text.replace("\u2019", "'")
    if _LOOK_MUSIC.search(text) and not _LOOK_SCREEN_WORDS.search(text):
        return None
    text = _TUDOR_LOOKS.sub(" ", text)
    if about_a_robot(text):  # a new look at him can't show him; the screenshot he names can go
        kept = _TABLET_EARLIER.search(text) or _TABLET_KEPT.search(text)
        return "robot" if _LOOKISH.search(text) and not kept else None
    if _TABLET_EARLIER.search(text) or _LOOK_LATER.search(text):
        return None
    if _TABLET_LOOK_ASK.search(text):
        return "look"
    if stale and _TABLET_THIS.search(text) and not _TABLET_AGAIN.search(text):
        return "look"
    return None


def look_call(text: str, recent_tools: frozenset[str]) -> ForcedCall | None:
    """look for a clear ask to look at the screen (only while looking is on). A follow-up
    ("look again", "and now?") goes by the turn before's tools (_turn), not `recent_tools`."""
    if _look is None:
        return None
    before = _turn["tools_before"]
    if before and before[-1] == "look" and _LOOK_AGAIN.match(text) and (
            set(before) == {"look"} or not _LOOK_AGAIN_BARE.match(text)):
        return ForcedCall("look", {"at": getattr(_look, "last_at", "screen")})
    asked = bool(_LOOK_ASK.match(text) or _LOOK_SCREEN_QUESTION.match(text))
    if not asked and _LOOK_THIS_QUESTION.match(text):
        riff = getattr(_dj, "riff_state", None)
        try:
            asked = riff is None or riff() != "playing"
        except Exception:
            asked = True
    if not asked or _LOOK_NOT.search(text) or _LOOK_LATER.search(text) or about_a_robot(text):
        return None
    at = "screens" if _BOTH_SCREENS.search(text) else "window" if _A_WINDOW.search(text) else "screen"
    return ForcedCall("look", {"at": at})


# "open the slicer", "close bambu studio", "what's open?": forced only for a name that surely is
# an app (apps.AppIndex.confident: whole names, aliases, desktop ids, WM classes; never keywords
# or a word of a name: "start a timer" isn't KTimer, "open the spec" isn't Spectacle), or for
# closing, an app that's open and named as surely. The desk's "open dummy" comes first (desk_call)
_APP_OPEN = re.compile(_SCREEN_LEAD + r"(?:open(?:\s+up)?|launch|fire\s+up|start\s+up|boot\s+up)\s+"
                       r"(?P<name>.+?)" + _SCREEN_END, re.IGNORECASE)
_APP_CLOSE = re.compile(_SCREEN_LEAD + r"(?:close|quit|exit|shut(?:\s+down)?|kill)\s+(?P<name>.+?)"
                        + _SCREEN_END, re.IGNORECASE)
_ON_LAPTOP = r"(?:\s+on\s+(?:my|the)\s+(?:laptop|screens?|computer|desktop))?"
_APP_LIST = re.compile(
    _SCREEN_LEAD + r"(?:what(?:'s|\s+is)\s+(?:open|running)" + _ON_LAPTOP
    + r"|(?:what|which)\s+(?:apps|windows|programs)\s+(?:are|do\s+i\s+have|have\s+i(?:\s+got)?"
    r"|i(?:'ve|\s+have)\s+got)\s+(?:open|running)(?:\s+(?:right\s+)?now)?" + _ON_LAPTOP
    + r"|what(?:'ve|\s+have)\s+i\s+got\s+(?:open|running)" + _ON_LAPTOP
    + r"|(?:list|show\s+me)\s+(?:my\s+|the\s+)?open\s+(?:apps|windows))" + _SCREEN_END, re.IGNORECASE)


def apps_call(text: str) -> ForcedCall | None:
    if _apps is None:
        return None
    if _APP_LIST.match(text):
        return ForcedCall("apps", {"action": "list"}) if getattr(_apps, "watching", False) else None
    if (opened := _APP_OPEN.match(text)) and _apps.index.confident(opened["name"]):
        return ForcedCall("apps", {"action": "open", "name": opened["name"]})
    if (closed := _APP_CLOSE.match(text)) and _apps.is_open(closed["name"], strong=True) and not (
            _robots is not None and _robots.dummy is not None and _dummy_app(closed["name"])):
        return ForcedCall("apps", {"action": "close", "name": closed["name"]})
    return None


def weather_call(text: str, recent_tools: frozenset[str], now: datetime.datetime,
                 last_reply: str = "") -> ForcedCall | None:
    """get_weather for a weather question or request, a time follow-up ("and saturday?") after a
    weather answer that isn't about the music, or a question back ("what's it reading?") right
    after Appy himself spoke about the weather (`last_reply`). After midnight a "tomorrow" pins the
    day: the model would count it from the calendar date."""
    said = normalise_days(text)
    if _BENCH_HEAT.search(said) or _NOT_WEATHER.search(said) or claude_usage_named.search(said):  # "my cloud usage"
        return None
    asked = bool(_WEATHER_ASK.search(said) or _WEATHER_TERSE.match(said))
    follow_up = ("get_weather" in recent_tools and _TIME_FOLLOW_UP.search(said)
                 and not _MUSIC_TALK.search(said)
                 and (asked or _WEATHER_FOLLOW_UP_LEAD.match(said)))
    ask_back = ((_WEATHER_ASK_BACK.match(said) or _WEATHER_DISPUTE.match(said))
                and not _OTHER_READING.search(last_reply)
                and any(_SPOKE_WEATHER.search(s) and not _NOT_WEATHER.search(s)
                        for s in re.split(r"[.!?]\s", last_reply)))
    if not (follow_up or ask_back or (asked and _WEATHER_WORDS.search(said))):
        return None
    after_midnight = effective_today(now) != now.date()
    pinned = ("day",) if after_midnight and re.search(r"\btomorrow\b", said, re.IGNORECASE) else ()
    return ForcedCall("get_weather", {"day": weather_day(said, now)}, pinned=pinned)


# Tools whose results go stale: the agent drops them from the history after each turn,
# so asking again calls the tool again (and shows its card) instead of reusing old data.
# "what's playing" answers go stale as fast as the weather, and so does the Claude usage
STALE_TOOLS = frozenset({"get_weather", "music_control", "power_strip_status", "led_strip_status",
                         "printer_status", "robot_status", "claude_usage"})


# Tudor's words for the current turn, when it began, his message before ("remind me in a
# minute" ... "yes please"), what desk_add filed this turn with its remind time dropped, and
# the tools called this turn and the turn before, in order (a look follow-up: look_call), and
# those of the last turn before this one that called any (a light follow-up: led_call)
# A question a tool sent back instead of acting ("delete the whole project?"). His very next
# message, if it's a yes, makes the call in code: the model answered "Opening it now" and called
# nothing (live 24 and 26 Dec). {"tool", "args"}
_asked: dict | None = None
ASKED_S = 90.0  # after that a "yeah" is about something else
_yes_to: dict | None = None  # what he said yes to this turn: that call goes through
NOTHING_DONE = "Nothing was done yet: he was asked this first."

_YES_LEAD = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|h?appy|bro|man|dude|uh|um|well|oh|please)\b\W*)+", re.I)
_YES_WORD = re.compile(r"^(?:yes|yeah|yep|yup|yea|sure(?:\s+thing)?|ok(?:ay)?|obviously|duh|correct|right|exactly"
                       r"|absolutely|definitely|affirmative|go\s+ahead|go\s+for\s+it|do\s+(?:it|that)|please\s+do"
                       r"|that(?:'s|\s+is)?\s+(?:the\s+)?(?:one|right|it))\b\W*", re.I)
_YES_BARE_ACT = re.compile(r"^(?:open|close|delete|remove|make|create|add)\s+(?:it|that|one)\b\W*", re.I)
_YES_SURELY = re.compile(r"^(?:of\s+course(?!\s+not)|what\s+(?:(?:the\s+\w+|else)\s+)*(?:do|did)\s+you\s+think"
                         r"(?:\s+i\s+(?:meant?|said|want(?:ed)?))?\W*$)", re.I)
_YES_FILLER = re.compile(r"^(?:(?:please|pls|thanks|thank\s+you|bud|buddy|bro|man|h?appy|sir|that|this|one|it|the|i|did|do"
                         r"|is|was|meant|mean|ahead|go|now|then|right|new|project|open|close|delete|remove|make|create|add"
                         r"|yes|yeah|yep|sure)\b\W*)*$", re.I)


_YEAH_RIGHT = re.compile(r"^\W*yeah\W+right\b\W*(?:(?:man|bro|dude|sir|h?appy)\W*)?$", re.I)
_YES_I_DID = re.compile(r"^(?:i\s+(?:did|do|meant?)|it\s+(?:is|was)|that's\s+it)\b(?!\s+not\b)", re.I)
_YES_VERB = re.compile(r"\b(open|close|delete|remove|make|create|add)\b", re.I)
# The verbs a yes may repeat, by the first word of the action he was asked about
_VERBS_FOR = {"open": ("open",), "close": ("close",), "delete": ("delete", "remove"), "remove": ("delete", "remove"),
              "rename": ("make",), "": ("make", "create", "add")}  # "": filing something, maybe in a new project


def says_yes(text: str, action: str | None = None) -> bool:
    """Whether his whole message is a yes to what he was just asked ("yeah", "of course I did",
    "what do you think I meant?"), and asks for nothing else. `action`: what he was asked about ("open",
    "delete_project"...): "close it" is no yes to deleting something."""
    said = text.replace("\u2019", "'").strip()
    bare = _YES_LEAD.sub("", said) or said  # "ok" alone is the yes itself
    if m := _YES_SURELY.match(bare):
        rest = bare[m.end():].lstrip(" ,.!")
        if not rest or (_YES_FILLER.match(rest) and not rest.endswith("?")):
            return True
        # "of course I did, I'm not a panda"; never enough to delete something
        return not (action or "").startswith("delete") and bool(_YES_I_DID.match(rest)) \
            and not re.search(r"\b(?:but|wait|stop|don't)\b", rest, re.I)
    if said.endswith("?") or _YEAH_RIGHT.match(said):  # "right now?", "yeah?"
        return False
    if any(verb.lower() not in _VERBS_FOR.get((action or "").split("_")[0], ()) for verb in _YES_VERB.findall(said)):
        return False
    m = _YES_WORD.match(bare) or _YES_BARE_ACT.match(bare)
    if m is None and bare != said:  # "ok do it", "please"
        plain = re.sub(r"^\W+", "", said)
        m = _YES_WORD.match(plain)
        bare = plain if m else bare
    return bool(m) and bool(_YES_FILLER.match(bare[m.end():]))


def _same_call(a: dict | None, tool: str, args: dict) -> bool:
    """The model may reword a filed text between the question and the call, never what it's about."""
    keys = ("action", "project", "move_to", "name", "kind")
    return bool(a) and a["tool"] == tool and all(
        str(a["args"].get(k) or "").lower() == str(args.get(k) or "").lower() for k in keys)


def _said_yes_to(tool: str, args: dict) -> bool:
    return _same_call(_yes_to, tool, args)


def _ask_first(tool: str, args: dict, question: str) -> str:
    """The tool's answer when Tudor must say yes first; his next message can (yes_call)."""
    global _asked
    _asked = {"tool": tool, "args": dict(args), "at": time.monotonic(), "question": question}
    return json.dumps({"say": question, "note": NOTHING_DONE})


def _heard_question(last_reply: str) -> bool:
    """Whether what he heard last was that question, maybe in the model's words: a round that failed
    never asked it, and his "ok" was to something else. "" (not known) counts as heard."""
    if not last_reply or _yes_to["question"] in last_reply:
        return True
    names = " ".join(str(_yes_to["args"].get(k) or "") for k in ("project", "name", "move_to"))
    return "?" in last_reply and not {*re.findall(r"[a-z0-9]+", names.lower())}.isdisjoint(
        re.findall(r"[a-z0-9]+", last_reply.lower()))


def forget_question() -> None:
    """Whatever he was asked isn't answered any more."""
    global _asked
    _asked = None


def yes_call(text: str) -> "ForcedCall | None":
    """The call his yes to the last question makes, else None."""
    if _yes_to is None or not says_yes(text, _yes_to["args"].get("action")):
        return None
    return ForcedCall(_yes_to["tool"], dict(_yes_to["args"]), pinned=tuple(_yes_to["args"]))


_worked: deque[tuple[str, float]] = deque(maxlen=8)  # the last calls that went through, and when
WORKED_S = 180.0  # "yeah, I added it" is about one this recent
_turn = {"text": "", "at": None, "before": "", "before_at": None, "no_time": {},
         "tools": [], "tools_before": (), "last_tools": (), "tablet_look": None, "look_failed": None}


def new_turn(user_text: str = "", now: datetime.datetime | None = None, redo: bool = False) -> None:
    """A message from Tudor (voice or typed) starts a turn; main calls this once per message,
    just before it stamps the message with the time (`now`: that time, for tests)."""
    global _asked, _yes_to
    # only his very next message answers a question, soon, and with nothing said by Appy in between:
    # "yeah" to a later "want some music?" must never delete the project he was asked about before
    lately = _asked is not None and time.monotonic() - _asked["at"] <= ASKED_S
    _yes_to = _asked if user_text and lately and not redo and says_yes(user_text, _asked["args"].get("action")) else None
    _asked = None
    if _turn["text"]:  # a presence turn has no words: his last message stays the one before
        _turn["before"], _turn["before_at"] = _turn["text"], _turn["at"]
    _turn["text"], _turn["at"] = user_text, now or datetime.datetime.now()
    _turn["no_time"], _turn["redo"] = {}, redo
    _turn["tools_before"], _turn["tools"] = tuple(_turn["tools"]), []
    _turn["last_tools"] = _turn["tools_before"] or _turn["last_tools"]
    _turn["tablet_look"] = None  # the look show_on_tablet took this turn, its result
    _turn["look_failed"] = None  # why this turn's last look kept no new screenshot
    if new := getattr(_dj, "new_turn", None):
        new()


def worked_lately(tool: str) -> bool:
    """Whether `tool` did its work in the last minutes: "yeah, I added it" is about that."""
    return any(name == tool and time.monotonic() - at <= WORKED_S for name, at in _worked)


def turn_text() -> str:
    """Tudor's exact words for the current turn, "" before any turn."""
    return _turn["text"]


def turn_time() -> datetime.datetime | None:
    """When the current turn began, None before any turn."""
    return _turn["at"]


def run_tool(name: str, arguments: str) -> str:
    """Run a tool by name. Errors come back as JSON for the model, never as exceptions."""
    _turn["tools"].append(name)
    fn = TOOL_MAP.get(name)
    if not fn:
        return json.dumps({"error": f"Unknown tool: {name}"})
    try:
        args = json.loads(arguments) if arguments and arguments.strip() else {}
    except json.JSONDecodeError as e:
        return json.dumps({"error": f"Invalid JSON arguments for {name}: {e}"})
    if not isinstance(args, dict):
        return json.dumps({"error": f"Arguments for {name} must be a JSON object"})
    if name != "music_playlist" and (clear := getattr(_dj, "clear_pending", None)):
        clear()  # a remove question is only answered by the very next playlist call
    try:
        result = fn(**args)
        if not str(result).lstrip().startswith('{"error"') and NOTHING_DONE not in str(result):
            _worked.append((name, time.monotonic()))
        return result
    except Exception as e:
        return json.dumps({"error": f"{name} failed: {type(e).__name__}: {e}"})


def weather_card(result: str) -> dict | None:
    """The UI card for a get_weather result, or None if it's an error or malformed.

    Now: the current temperature. A forecast day: its high and low, plus the weekday.
    """
    try:
        data = json.loads(result)
        if "forecast" in data:
            f = data["forecast"]
            temp, low = float(f["high_c"]), float(f["low_c"])
            code, is_day, when = f.get("code"), True, str(f["weekday"])[:3]
            condition = f.get("condition", "")
        else:
            cur = data["current"]
            temp, low, when = float(cur["temp_c"]), None, None
            code, is_day = cur.get("code"), cur.get("is_day", True)
            condition = cur.get("condition", "")
    except (ValueError, TypeError, KeyError):
        return None
    day_icon, night_icon = WMO_ICON.get(code, ("cloudy", "cloudy"))
    return {
        "widget": "weather",
        "city": str(data.get("city", "")),
        "temp_c": temp,
        "low_c": low,
        "when": when,
        "condition": str(condition),
        "icon": day_icon if is_day else night_icon,
    }


def prefetch():
    """Warm the weather cache in the background so the first ask is instant."""

    def warm():
        try:
            _fetch_weather()
        except Exception:
            pass  # offline at startup: the first real call will try again

    threading.Thread(target=warm, daemon=True).start()
