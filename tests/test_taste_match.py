"""The mishearing fix: play_music prefers the closest-sounding thing in Tudor's music,
without "correcting" real requests for songs outside it.

The fake Spotify answers are what real Spotify search returned for Tudor's account
(2026-11-28), so the decision is tested against the hits it really has to beat.
"""
import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from dj import DJ
from taste.library import Library
from taste.match import Matcher, normalize, phonetic, text_score
from tests.test_dj import DJTestCase, FakeRiff, FakeSpotify

FIXTURE = Path(__file__).parent / "fixtures" / "library_small.json"


def fixture_library(path=FIXTURE) -> Library:
    lib = Library(path)
    assert lib.load(), f"couldn't load {path}"
    return lib


def song(name, artist, uri=None):
    slug = name.lower().replace(" ", "-")
    return {"name": name, "artist": artist, "uri": uri or f"spotify:track:sp-{slug}",
            "album_uri": f"spotify:album:sp-{slug}"}


def artist(name):
    return {"name": name, "uri": f"spotify:artist:{name.lower().replace(' ', '-')}"}


# What Spotify's search really answered, top hit first
SEARCHES = {
    ("call my bullies", "track"): [song("Someone To Call My Lover", "Janet Jackson"),
                                   song("Black Hole Sun", "Soundgarden")],
    ("car my police", "track"): [song("Policeman", "Eva Simons"),
                                 song("Call The Police", "G-Girls")],
    ("pranks", "artist"): [artist("Prankstar"), artist("Jung Kook"), artist("Pranksters")],
    ("Prince", "artist"): [artist("Prince"), artist("Oscar")],
    ("hovet by basement", "track"): [song("Covet", "Basement"), song("BASEMENT", "LetiBlu")],
    ("kissed by prince", "track"): [song("Kiss", "Prince"), song("Kiss from a Rose", "Seal")],
    ("yellow by coldplay", "track"): [song("Yellow", "Coldplay"),
                                      song("Yellow by Coldplay", "Project Mork")],
    ("hello by adele", "track"): [song("Hello", "Adele"),
                                  song("Hello (made popular by Adele) [backing version]", "Party Tyme")],
    ("hello", "track"): [song("Hello", "Lionel Richie"), song("Hello", "Adele")],
    ("yellow", "track"): [song("Yellow", "Coldplay"), song("Yellow Ledbetter", "Pearl Jam")],
    ("enter sand man", "track"): [song("Enter Sandman - Remastered 2021", "Metallica")],
    ("gary more", "artist"): [artist("Gary Moore"), artist("Gary Hoey")],
    ("plenty", "artist"): [artist("Mr Plenty"), artist("Plenty")],
    ("Plini", "artist"): [artist("Plínio Profeta"), artist("Plini")],
    ("paper man", "track"): [song("Paper Man", "Ray LaMontagne"), song("Paper Planes", "M.I.A.")],
    ("keys", "track"): [song("Keys to the Kingdom", "Linkin Park"), song("Love", "Keyshia Cole")],
    ("karma police by pierce the veil", "track"): [song("Karma Police", "Pierce The Veil")],
    ("hurt", "track"): [song("Hurt", "Johnny Cash"), song("Never Hurt Again", "Mint Condition")],
    ("halo", "track"): [song("Halo", "Beyoncé"), song("Halo", "Depeche Mode")],
    ("blondie", "artist"): [artist("Blondie"), artist("Michael Sembello")],
    ("drive slow", "track"): [song("Drive Slow", "Kanye West")],
    ("mr brightside", "track"): [song("Mr. Brightside", "The Killers")],
    ("in the end", "track"): [song("In the End", "Linkin Park")],
    ("clocks", "track"): [song("Clocks", "Coldplay"), song("Viva La Vida", "Coldplay")],
    ("love", "track"): [song("Love Struck Baby", "Stevie Ray Vaughan"),
                        song("Love Hungry Man", "AC/DC")],
    ("night train", "track"): [song("Nightrain", "Guns N' Roses", "spotify:track:sp-gnr")],
    ("moonflower", "track"): [song("Moonflower", "Jade Monet")],
    ("atlas by plini", "track"): [song("Atlas, Rise!", "Metallica")],
    ("killers", "artist"): [artist("The Killers"), artist("Killers")],
    ("beatles", "artist"): [artist("The Beatles"), artist("Beatles Revival Band")],
    ("roxanne police", "track"): [song("Roxanne", "The Police")],
    ("hey jude beatles", "track"): [song("Hey Jude - Remastered 2015", "The Beatles")],
    ("sadie", "artist"): [artist("Sadie Jean"), artist("Sade")],
    ("Sade", "artist"): [artist("Sade")],
    ("the unforgiven three", "track"): [song("The Unforgiven", "Metallica", "spotify:track:sp-u1")],
    ("unforgiven 3", "track"): [song("The Unforgiven", "Metallica", "spotify:track:sp-u1")],
    ("the unforgiven", "track"): [song("The Unforgiven", "Metallica", "spotify:track:sp-u1")],
}


class SearchSpotify(FakeSpotify):
    """Answers each (query, kind) the way real Spotify did; unknown ones find nothing."""

    def __init__(self, searches=SEARCHES, **kwargs):
        super().__init__(**kwargs)
        self._by_query = searches

    def search(self, query, kind, limit=5):
        self.calls.append(("search", query, kind))
        return self._by_query.get((query, kind), [])


class MatchDJTestCase(DJTestCase):
    def setUp(self):
        super().setUp()
        self.library = fixture_library()
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def dj(self, riff=None, spotify="default", library="default"):
        self.riff = riff or FakeRiff()
        self.spotify = SearchSpotify() if spotify == "default" else spotify
        lib = self.library if library == "default" else library
        return DJ(self.riff, self.spotify, sleep=lambda s: None,
                  matcher=Matcher(lib) if lib is not None else None)

    def play(self, query, kind="track", **kw) -> dict:
        return self.run_tool(self.dj(**kw).play_music, query, kind)

    def played(self):
        plays = self.spotify_calls("play")
        self.assertEqual(len(plays), 1, plays)
        _, _, context, uris, *offset = plays[0]
        return offset[0] if offset else (context or uris[0])

    def track_uri(self, title, artist_name):
        return next(t.uri for t in self.library.tracks()
                    if t.title == title and t.artist == artist_name)


class MishearingTests(MatchDJTestCase):
    def test_real_mishearings_are_fixed(self):
        cases = [
            ("call my bullies", "track", "Karma Police by Radiohead"),
            ("car my police", "track", "Karma Police by Radiohead"),
            ("pranks", "artist", "Prince"),
            ("hovet by basement", "track", "Covet by Basement"),
            ("kissed by prince", "track", "Kiss by Prince"),
        ]
        for query, kind, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query, kind)["playing"], expected)

    def test_mishearing_plays_his_copy_from_its_album(self):
        self.play("call my bullies")
        uri = self.track_uri("Karma Police", "Radiohead")
        self.assertEqual(self.spotify_calls("play"),
                         [("play", "appy-id", "spotify:album:fixture-karma-police", None, uri)])

    def test_a_mishearing_is_logged(self):
        self.play("call my bullies")
        self.assertIn('heard "call my bullies": playing Karma Police by Radiohead from the library',
                      self.log.getvalue())

    def test_misheard_artist_plays_that_artist_on_spotify(self):
        self.play("pranks", "artist")
        self.assertEqual(self.played(), "spotify:artist:prince")

    def test_misheard_title_with_a_useless_spotify_answer(self):
        sp = SearchSpotify({("hovet by basement", "track"): [song("BASEMENT", "LetiBlu")]})
        result = self.play("hovet by basement", spotify=sp)
        self.assertEqual(result["playing"], "Covet by Basement")
        self.assertEqual(self.played(), self.track_uri("Covet", "Basement"))

    def test_misheard_library_entries(self):
        cases = [
            ("enter sand man", "track", "Enter Sandman by Metallica"),
            ("gary more", "artist", "Gary Moore"),
            ("plenty", "artist", "Plini"),
            ("sweet child of mine", "track", "Sweet Child O' Mine by Guns N' Roses"),
        ]
        for query, kind, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query, kind)["playing"], expected)

    def test_library_artist_resolves_to_the_exact_spotify_artist(self):
        # Spotify ranks "Plínio Profeta" above Plini for the bare name
        self.play("plenty", "artist")
        self.assertEqual(self.played(), "spotify:artist:plini")

    def test_queueing_a_mishearing_queues_his_copy(self):
        dj = self.dj()
        result = self.run_tool(dj.play_music, "car my police", "track", queue=True)
        self.assertEqual(self.spotify_calls("queue"),
                         [("queue", self.track_uri("Karma Police", "Radiohead"), "appy-id")])
        self.assertEqual(result["playing"], "Karma Police by Radiohead")


class CorrectRequestTests(MatchDJTestCase):
    def test_correct_requests_are_left_alone(self):
        cases = [
            ("yellow by coldplay", "track", "Yellow by Coldplay"),
            ("hello by adele", "track", "Hello by Adele"),
            ("hello", "track", "Hello by Lionel Richie"),  # not Hello Euphoria
            ("yellow", "track", "Yellow by Coldplay"),
        ]
        for query, kind, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query, kind)["playing"], expected)

    def test_near_collisions_with_his_music_are_left_alone(self):
        cases = [
            # sounds exactly like Plini's Paper Moon: sound alone never skips Spotify
            ("paper man", "track", "Paper Man by Ray LaMontagne"),
            # "keys" and "kiss" are the same two sounds; too short to call it a mishearing
            ("keys", "track", "Keys to the Kingdom by Linkin Park"),
            # the right title by another artist isn't his Radiohead copy
            ("karma police by pierce the veil", "track", "Karma Police by Pierce The Veil"),
            ("hurt", "track", "Hurt by Johnny Cash"),  # not Plini's Heart
            ("halo", "track", "Halo by Beyoncé"),  # not No Halo
            ("blondie", "artist", "Blondie"),  # sounds as close to Plini as "plenty" does
            ("drive slow", "track", "Drive Slow by Kanye West"),  # not Drive
            ("mr brightside", "track", "Mr. Brightside by The Killers"),  # not Mr. Brownstone
            ("in the end", "track", "In the End by Linkin Park"),  # not Innuendo
            ("clocks", "track", "Clocks by Coldplay"),  # not LAX
            ("love", "track", "Love Struck Baby by Stevie Ray Vaughan"),  # not My Love
        ]
        for query, kind, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query, kind)["playing"], expected)

    def test_a_dropped_the_still_matches_spotifys_hit(self):
        cases = [
            ("killers", "artist", "The Killers"),  # not The Cars
            ("beatles", "artist", "The Beatles"),
            ("roxanne police", "track", "Roxanne by The Police"),  # not Karma Police
            ("hey jude beatles", "track", "Hey Jude - Remastered 2015 by The Beatles"),
        ]
        for query, kind, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query, kind)["playing"], expected)

    def test_a_short_name_is_never_called_a_mishearing(self):
        # "sadie" is one letter off Sade, but too short to tell a mishearing from a name
        self.assertEqual(self.play("sadie", "artist")["playing"], "Sadie Jean")

    def test_numbers_said_as_words(self):
        cases = [
            ("the unforgiven three", "The Unforgiven III"),
            ("unforgiven 3", "The Unforgiven III"),
            ("the unforgiven", "The Unforgiven"),
        ]
        for query, title in cases:
            with self.subTest(query=query):
                self.assertEqual(self.play(query)["playing"], f"{title} by Metallica")
                self.assertEqual(self.played(), self.track_uri(title, "Metallica"))

    def test_a_near_library_title_still_asks_spotify(self):
        # "night train" is 90 against Nightrain: close, but not sure enough to skip search
        result = self.play("night train")
        self.assertEqual(self.spotify_calls("search"), [("search", "night train", "track")])
        self.assertEqual(result["playing"], "Nightrain by Guns N' Roses")

    def test_exact_library_hit_skips_search(self):
        cases = [
            ("moonflower", "Moonflower", "Plini"),  # Spotify's top hit is Jade Monet's
            ("atlas by plini", "Atlas", "Plini"),  # Spotify's is Metallica's Atlas, Rise!
            ("Karma Police", "Karma Police", "Radiohead"),
            ("karma police radiohead", "Karma Police", "Radiohead"),
            ("no one like you", "No One Like You", "Scorpions"),
        ]
        for query, title, artist_name in cases:
            with self.subTest(query=query):
                result = self.play(query)
                self.assertEqual(self.spotify_calls("search"), [])
                self.assertEqual(result["playing"], f"{title} by {artist_name}")
                self.assertEqual(self.played(), self.track_uri(title, artist_name))

    def test_exact_library_artist_skips_the_fuzzy_search(self):
        self.play("plini", "artist")
        # (then a song of Plini's is looked for: none here, so his context plays)
        self.assertEqual([c for c in self.spotify_calls("search") if c[2] == "artist"],
                         [("search", "Plini", "artist")])
        self.assertEqual(self.played(), "spotify:artist:plini")

    def test_sure_library_artist_spotify_lacks_takes_the_normal_path(self):
        # "cars" is The Cars in his library, but Spotify's search for that name finds
        # only someone else: play what the query itself finds, not that someone
        sp = SearchSpotify({("The Cars", "artist"): [artist("Cars Soundtrack")],
                            ("cars", "artist"): [artist("The Cars")]})
        result = self.play("cars", "artist", spotify=sp)
        self.assertEqual(result["playing"], "The Cars")
        self.assertEqual(self.played(), "spotify:artist:the-cars")

    def test_plain_version_wins_over_a_live_one(self):
        self.play("whiplash")
        self.assertEqual(self.played(), self.track_uri("Whiplash - Remastered", "Metallica"))

    def test_albums_and_playlists_never_use_the_library(self):
        sp = SearchSpotify({("one", "album"): [{"name": "One", "uri": "spotify:album:beatles1",
                                                "artist": "The Beatles"}]})
        result = self.play("one", "album", spotify=sp)
        self.assertEqual(result["playing"], "One by The Beatles")


# The real library's songs and artists that mood phrases reached by sound (re-review,
# 2026-11-28, over ~/.cache/appy), added to the fixture for the vibe tests
SOUND_ALIKES = [("Something Right", "Microwave"), ("Wrong", "Microwave"),
                ("Something In The Way", "Nirvana"), ("Tightrope", "Stevie Ray Vaughan"),
                ("Mononokay", "Sorority Noise"), ("Dreams", "Van Halen"),
                ("Asayake", "CASIOPEA"), ("Day One", "Stephen Day"), ("Mellow", "Mellow"),
                ("Remember Summer Days", "Anri")]
MOOD_PHRASES = ["something rainy", "something dreamy", "something good", "something different",
                "something for dinner", "something summery", "something weird", "something new",
                "acoustic", "road trip", "morning", "reading", "dreamy music", "guitar music",
                "coffee shop", "something angry"]


def sound_alike_library() -> Library:
    data = json.loads(FIXTURE.read_text())
    for n, (title, by) in enumerate(SOUND_ALIKES):
        data["tracks"].append({"uri": f"spotify:track:alike{n}", "title": title, "artists": [by],
                               "album": title, "album_uri": f"spotify:album:alike{n}",
                               "liked": True, "playlists": []})
    path = Path(tempfile.mkdtemp()) / "library.json"
    path.write_text(json.dumps(data))
    return fixture_library(path)


class VibeNamesHisMusicTests(MatchDJTestCase):
    """The model sends a misheard artist as a vibe ("play some plenty" is Plini): once the
    vibe filler is gone, one of his artists by the mishearing rules plays that artist, and
    a song only by its (nearly) exact title. Real vibe words never get that far, and a
    word that's neither is still mapped to a vibe."""

    class LLM:
        def __init__(self):
            self.asked = []

        def complete_json(self, prompt, schema, timeout=None):
            self.asked.append(prompt)
            return {"vibes": ["upbeat"]}

    def setUp(self):
        super().setUp()
        self.library = sound_alike_library()

    def vibe(self, query, spotify=None):
        from taste.autodj import AutoDJ
        from taste.history import History
        from tests.test_taste_autodj import FakePicker, FakeRadio
        self.riff, self.spotify = FakeRiff(), spotify or SearchSpotify()
        self.picker, self.radio, self.llm = FakePicker(), FakeRadio(), self.LLM()
        auto = AutoDJ(self.picker, self.radio, self.spotify, History(), library=self.library,
                      llm=self.llm, spawn=lambda fn: None)
        dj = DJ(self.riff, self.spotify, sleep=lambda s: None, matcher=Matcher(self.library),
                auto_dj=auto)
        return self.run_tool(dj.play_music, query, "vibe")

    def assert_vibe(self, result, vibes=None):
        self.assertTrue(self.picker.calls, result)
        if vibes is not None:
            self.assertEqual(self.picker.calls[0][0], vibes)
        self.assertIn("vibe", result)
        self.assertNotIn("note", result)

    def test_a_misheard_artist_plays_that_artist(self):
        for query in ("plenty", "some plenty", "something plenty music"):
            with self.subTest(query=query):
                result = self.vibe(query)
                self.assertEqual(self.played(), "spotify:artist:plini")
                self.assertEqual(result["playing"], "Plini")
                self.assertIn("Plini", result["note"])
                self.assertEqual((self.picker.calls, self.llm.asked), ([], []))  # no vibe at all

    def test_a_misheard_artist_spotify_knows_is_still_a_vibe(self):
        # live: Spotify has a real artist "Plenty", so there "plenty" stays a vibe
        sp = SearchSpotify({("plenty", "artist"): [artist("Plenty"), artist("Mr Plenty")]})
        self.assert_vibe(self.vibe("plenty", spotify=sp))

    def test_a_song_only_by_its_exact_title(self):
        result = self.vibe("karma police")
        self.assertEqual(result["playing"], "Karma Police by Radiohead")
        self.assertEqual(self.radio.named("start")[0][1], self.track_uri("Karma Police", "Radiohead"))
        self.assertEqual(self.llm.asked, [])
        # a misheard title is no reason to leave the vibe (Spotify's search isn't asked
        # for a song; only whether the words are exactly some artist's name)
        self.assert_vibe(self.vibe("call my bullies"))
        self.assertEqual(self.spotify_calls("search"), [("search", "call bullies", "artist")])

    def test_mood_phrases_that_sound_like_his_music_stay_vibes(self):
        # seen in the re-review: each of these reached a song or artist of his at 80-93,
        # with only Spotify's search in the way; here Spotify finds nothing for the phrase
        # (but has each of his artists, so one could be played)
        his = {(a, "artist"): [artist(a)] for a in self.library.artists()}
        for query in MOOD_PHRASES:
            with self.subTest(query=query):
                self.assert_vibe(self.vibe(query, spotify=SearchSpotify(his)))

    def test_vibe_words_stay_vibes(self):
        for query, vibes in (("chill", {"chill"}), ("something heavy", {"heavy"}),
                             ("mellow", {"mellow"}),  # also an artist and a song of his
                             ("something for soldering", {"upbeat"})):
            with self.subTest(query=query):
                self.assert_vibe(self.vibe(query), vibes)

    def test_filler_alone_is_a_vibe(self):
        for query in ("something", "some music", "something for me"):
            with self.subTest(query=query):
                self.assert_vibe(self.vibe(query, spotify=SearchSpotify({})))

    def test_an_artist_outside_his_music_sent_as_a_vibe_plays_that_artist(self):
        # Seen live: "play some more kenny hits" came as the vibe "Kenny Loggins hits" and
        # Frank Sinatra played; Kenny Loggins isn't in his music
        kenny = [{**artist("Kenny Loggins"), "popularity": 68}, artist("Loggins & Messina")]
        searches = {("Kenny Loggins", "artist"): kenny, ("kenny loggins", "artist"): kenny}
        for query in ("Kenny Loggins hits", "more Kenny Loggins", "Kenny Loggins greatest hits",
                      "the best of kenny loggins", "top kenny loggins songs"):
            with self.subTest(query=query):
                result = self.vibe(query, spotify=SearchSpotify(searches))
                self.assertEqual(self.played(), "spotify:artist:kenny-loggins")
                self.assertEqual(result["playing"], "Kenny Loggins")
                self.assertIn("Kenny Loggins", result["note"])
                self.assertNotIn("your music", result["note"])
                self.assertEqual((self.picker.calls, self.llm.asked), ([], []))  # no vibe at all

    def test_only_an_exact_artist_name_of_two_words_or_more_leaves_the_vibe(self):
        # a mood word alone can be someone's name ("Funky"); a phrase only near a name isn't one
        sp = {("funky", "artist"): [artist("Funky")],
              ("rainy day", "artist"): [artist("Rainy Day Band"), artist("Rainy Days")]}
        for query in ("funky", "rainy day"):
            with self.subTest(query=query):
                self.assert_vibe(self.vibe(query, spotify=SearchSpotify(sp)))
        self.assertNotIn(("search", "funky", "artist"), self.spotify.calls)

    def test_an_artist_named_beside_vibe_words_plays_that_artist(self):
        # Seen live 11 Dec: "play some funky prince jams" came as the vibe "funky prince jams";
        # "jams" (a playlist word) made it a vibe, "prince" was dropped and Albert King played
        result = self.vibe("funky prince jams")
        self.assertEqual(self.played(), "spotify:artist:prince")
        self.assertEqual(result["playing"], "Prince")
        self.assertIn("Prince", result["note"])
        self.assertEqual((self.picker.calls, self.llm.asked), ([], []))

    def test_an_artist_outside_his_music_beside_vibe_words_plays_that_artist(self):
        sp = SearchSpotify({("lizzo", "artist"): [artist("Lizzo"), artist("Lizzo Fan Club")]})
        result = self.vibe("some funky lizzo jams", spotify=sp)
        self.assertEqual(self.played(), "spotify:artist:lizzo")
        self.assertIn("Lizzo", result["note"])

    def test_other_words_beside_vibe_words_that_name_no_artist_stay_the_vibe(self):
        # live 11 Dec, Spotify's top artist for these: rainy bear, Summer Walker, Nightwish
        sp = SearchSpotify({("rainy", "artist"): [artist("rainy bear")],
                            ("summer", "artist"): [artist("Summer Walker")],
                            ("late night", "artist"): [artist("Nightwish")]})
        for query, vibes in (("some chill rainy jams", {"chill", "jams"}),
                             ("upbeat summer stuff", {"upbeat"}),
                             ("late night chill", {"chill"}),
                             ("funky jams", {"smooth", "jams"})):
            with self.subTest(query=query):
                self.assert_vibe(self.vibe(query, spotify=sp), vibes)

    ARTIST_PHRASES = ["rainy day", "road trip", "late night drive", "night drive", "coffee shop",
                      "sunday morning", "city pop", "yacht rock", "video game music"]

    def test_mood_phrases_that_are_some_artists_name_stay_vibes(self):
        # (review) each is exactly the name of some artist on Spotify: lower in its search,
        # or at the top but hardly listened to; never a reason to leave the vibe
        def obscure(name):
            return {**artist(name.title()), "popularity": 9}
        for query in self.ARTIST_PHRASES:
            words = query.replace(" music", "")
            for hits in ([{**artist("Someone Famous"), "popularity": 80}, obscure(words)],
                         [obscure(words), {**artist("Someone Famous"), "popularity": 80}]):
                with self.subTest(query=query, top=hits[0]["name"]):
                    self.assert_vibe(self.vibe(query, spotify=SearchSpotify({(words, "artist"): hits})))

    def test_a_failed_artist_lookup_still_plays_the_vibe(self):
        from spotify import SpotifyRateLimited

        class Failing(SearchSpotify):
            def search(self, query, kind, limit=5):
                raise SpotifyRateLimited(60.0, "search", now=0.0)
        self.assert_vibe(self.vibe("rainy day", spotify=Failing()))

    def test_a_name_outside_his_music_is_still_a_vibe(self):
        # sounds as close to Plini as "plenty" does, but Spotify knows Blondie
        result = self.vibe("blondie")
        self.assertTrue(self.llm.asked)
        self.assert_vibe(result, {"upbeat"})


class NoLibraryTests(MatchDJTestCase):
    def test_no_library_falls_back_to_search(self):
        not_ready = Library(Path(tempfile.gettempdir()) / "appy-test-no-such-library.json")
        for library in (not_ready, None):
            with self.subTest(library=library):
                result = self.play("call my bullies", library=library)
                self.assertEqual(self.spotify_calls("search"),
                                 [("search", "call my bullies", "track")])
                self.assertEqual(result["playing"], "Someone To Call My Lover by Janet Jackson")

    def test_a_broken_matcher_falls_back_to_search(self):
        class Broken(Matcher):
            def best(self, query, kind):
                raise ValueError("bad index")

        self.spotify = SearchSpotify()
        dj = DJ(FakeRiff(), self.spotify, sleep=lambda s: None, matcher=Broken(self.library))
        result = self.run_tool(dj.play_music, "call my bullies", "track")
        self.assertEqual(result["playing"], "Someone To Call My Lover by Janet Jackson")
        self.assertIn("[music] library match failed: ValueError: bad index", self.log.getvalue())

    def test_no_library_and_no_hits_is_still_an_error(self):
        not_ready = Library(Path(tempfile.gettempdir()) / "appy-test-no-such-library.json")
        result = self.play("zzqx", library=not_ready)
        self.assertIn("zzqx", result["error"])

    def test_nothing_close_anywhere_is_an_error(self):
        result = self.play("zzqx nonsense")
        self.assertIn("zzqx nonsense", result["error"])
        self.assertEqual(self.spotify_calls("play"), [])


class NormalizeTests(unittest.TestCase):
    def test_strips_featured_artists(self):
        self.assertEqual(normalize("Red to Black (feat. Kenna, Jonah Matranga & Styles of Beyond)"),
                         "red to black")
        self.assertEqual(normalize("Slow Jamz ft. Kanye West"), "slow jamz")
        self.assertEqual(normalize("Slow Jamz feat. Kanye West"), "slow jamz")
        self.assertEqual(normalize("Little Feat"), "little feat")

    def test_strips_versions(self):
        self.assertEqual(normalize("Bohemian Rhapsody - Remastered 2011"), "bohemian rhapsody")
        self.assertEqual(normalize("Lithium (Live)"), "lithium")
        self.assertEqual(normalize("Nevermind [Deluxe]"), "nevermind")
        self.assertEqual(normalize("Smooth Operator - Single Version"), "smooth operator")
        self.assertEqual(normalize("Whiplash - Live At The Espace Balard, Paris, France / "
                                   "February 9th, 1984"), "whiplash")
        self.assertEqual(normalize("Talking In Your Sleep (2023 Remaster)"), "talking in your sleep")

    def test_keeps_dashes_that_are_part_of_the_title(self):
        self.assertEqual(normalize('Metropolis - Part I: "The Miracle and the Sleeper"'),
                         "metropolis part 1 the miracle and the sleeper")

    def test_apostrophes_accents_and_ampersands(self):
        self.assertEqual(normalize("Sweet Child O’ Mine"), "sweet child o mine")
        self.assertEqual(normalize("Sweet Child O' Mine"), "sweet child o mine")
        self.assertEqual(normalize("Flâneur"), "flaneur")
        self.assertEqual(normalize("Beyoncé"), "beyonce")
        self.assertEqual(normalize("Tarred & Feathered"), "tarred and feathered")
        self.assertEqual(normalize("Salt + Charcoal"), "salt and charcoal")
        self.assertEqual(normalize("Rock 'N' Roll Damnation"), "rock and roll damnation")
        self.assertEqual(normalize("Guns N' Roses"), normalize("guns and roses"))

    def test_numbers_one_way(self):
        for text in ("The Unforgiven III", "the unforgiven three", "The Unforgiven 3"):
            self.assertEqual(normalize(text), "the unforgiven 3")
        self.assertEqual(normalize("Every Drop of Blood, Pt. II"), "every drop of blood pt 2")
        self.assertEqual(normalize("Twenty One Pilots"), "20 1 pilots")
        self.assertEqual(normalize("XX"), "20")

    def test_brackets_go_unless_kept(self):
        self.assertEqual(normalize("Don't You (Forget About Me)"), "dont you")
        self.assertEqual(normalize("Don't You (Forget About Me)", keep_brackets=True),
                         "dont you forget about me")
        self.assertEqual(normalize("Lithium (Live)", keep_brackets=True), "lithium")


class TextScoreTests(unittest.TestCase):
    def test_a_dropped_the_still_counts(self):
        self.assertGreaterEqual(text_score("killers", "The Killers"), 90)
        self.assertGreaterEqual(text_score("beatles", "The Beatles"), 90)
        self.assertGreaterEqual(text_score("roxanne police", "Roxanne", ["The Police"]), 90)
        self.assertGreaterEqual(text_score("hey jude beatles", "Hey Jude - Remastered 2015",
                                           ["The Beatles"]), 90)
        self.assertGreaterEqual(text_score("the killers", "Killers"), 90)


class PhoneticTests(unittest.TestCase):
    def test_sounds_alike_codes_alike(self):
        self.assertEqual(phonetic("Gary Moore"), phonetic("gary more"))
        self.assertEqual(phonetic("Karma Police").replace(" ", ""),
                         phonetic("car my police").replace(" ", ""))
        self.assertEqual(phonetic("Prince"), "PRNS")

    def test_numbers_sound_like_themselves(self):
        self.assertEqual(phonetic("1612"), "1612")


class MatcherTests(unittest.TestCase):
    def test_best_track_and_artist(self):
        m = Matcher(fixture_library())
        track, score = m.best("call my bullies", "track")
        self.assertEqual(track.label, "Karma Police by Radiohead")
        self.assertGreaterEqual(score, 80)
        name, score = m.best("pranks", "artist")
        self.assertEqual(name, "Prince")

    def test_featured_artists_count(self):
        m = Matcher(fixture_library())
        track, score = m.best("slow jamz by kanye west", "track")
        self.assertEqual(track.title, "Slow Jamz")
        self.assertGreaterEqual(score, 95)

    def test_title_in_brackets_counts(self):
        track, score = Matcher(fixture_library()).best("forget about me", "track")
        self.assertEqual(track.title, "Don't You (Forget About Me)")
        self.assertGreaterEqual(score, 80)

    def test_not_ready_is_none(self):
        m = Matcher(Library(Path(tempfile.gettempdir()) / "appy-test-no-such-library.json"))
        self.assertIsNone(m.best("karma police", "track"))

    def test_follows_a_rebuilt_library(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "library.json"
            data = json.loads(FIXTURE.read_text())
            path.write_text(json.dumps(data))
            lib = fixture_library(path)
            m = Matcher(lib)
            self.assertNotEqual(m.best("wonderwall", "track")[0].title, "Wonderwall")
            data["built_at"] += 86400
            data["tracks"].append({"uri": "spotify:track:ww", "title": "Wonderwall",
                                   "artists": ["Oasis"], "album": "Morning Glory",
                                   "album_uri": "spotify:album:mg", "liked": True,
                                   "playlists": []})
            path.write_text(json.dumps(data))
            self.assertTrue(lib.load())
            self.assertEqual(m.best("wonderwall", "track"), (lib.by_uri("spotify:track:ww"), 100))

    def test_fast_on_a_full_size_library(self):
        with tempfile.TemporaryDirectory() as d:
            data = json.loads(FIXTURE.read_text())
            base = data["tracks"]
            data["tracks"] = [{**t, "uri": f"{t['uri']}-{i}", "title": f"{t['title']} {word}"}
                              for i, word in enumerate(["", "Again", "Reprise", "Blue", "Night",
                                                        "Two", "Home", "Gold", "Fire", "Road",
                                                        "Rain", "Light", "Heart", "Dream",
                                                        "Ghost", "Stone", "Wild", "Echo"])
                              for t in base]
            self.assertGreater(len(data["tracks"]), 800)
            path = Path(d) / "library.json"
            path.write_text(json.dumps(data))
            m = Matcher(fixture_library(path))
            m.best("warm up", "track")  # builds the index
            queries = ["call my bullies", "pranks", "hovet by basement", "yellow by coldplay",
                       "enter sand man", "no one like you scorpions"] * 5
            start = time.perf_counter()
            for q in queries:
                m.best(q, "track")
                m.best(q, "artist")
            per_query = (time.perf_counter() - start) / (2 * len(queries))
            self.assertLess(per_query, 0.050)


if __name__ == "__main__":
    unittest.main()
