import unittest

from streaming import ExpressionTagParser, SpeechChunker, pop_ready_chunk


def feed_all(parser: ExpressionTagParser, pieces: list[str]) -> str:
    out = "".join(parser.feed(p) for p in pieces)
    return out + parser.flush()


class PopReadyChunkTests(unittest.TestCase):
    """Kokoro voices each chunk as its own utterance, so a chunk that ends at a comma
    gets a sentence's falling tone. Chunks are therefore always whole sentences."""

    def test_no_boundary_returns_buffer(self):
        self.assertEqual(pop_ready_chunk("Hello there"), (None, "Hello there"))

    def test_never_splits_at_a_comma(self):
        # Regression: "That sounds like a plan, boss." came out as "...a plan. Boss."
        self.assertEqual(
            pop_ready_chunk("That sounds like a plan, boss"), (None, "That sounds like a plan, boss")
        )
        self.assertEqual(
            pop_ready_chunk("That sounds like a plan, boss. Want"),
            ("That sounds like a plan, boss.", "Want"),
        )

    def test_a_short_opening_sentence_goes_on_its_own(self):
        # Used to be glued to the next sentence to reach a minimum length
        self.assertEqual(pop_ready_chunk("Finally. I was"), ("Finally.", "I was"))

    def test_sentence_end_needs_following_whitespace(self):
        # "3." could still become "3.5": wait until the stream moves on
        self.assertEqual(pop_ready_chunk("It's 3."), (None, "It's 3."))


class SpeechChunkerTests(unittest.TestCase):
    def test_streams_sentences_and_flushes_tail(self):
        c = SpeechChunker()
        self.assertEqual(c.feed("The weather today is "), [])
        self.assertEqual(c.feed("lovely, warm and sunny"), [])
        self.assertEqual(
            c.feed(". Grab a hat, ok! Bye"),
            ["The weather today is lovely, warm and sunny.", "Grab a hat, ok!"],
        )
        self.assertEqual(c.flush(), "Bye")
        self.assertEqual(c.flush(), "")

    def test_flush_strips_whitespace(self):
        c = SpeechChunker()
        c.feed("   ")
        self.assertEqual(c.flush(), "")


class ExpressionTagParserTests(unittest.TestCase):
    def test_tag_in_one_piece(self):
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["[happy] Hello!"]), "Hello!")
        self.assertEqual(p.expression, "happy")

    def test_tag_split_across_pieces(self):
        p = ExpressionTagParser()
        self.assertEqual(p.feed("  [Cur"), "")
        self.assertEqual(p.feed("ious]"), "")
        self.assertEqual(p.feed(" What?"), " What?")
        self.assertEqual(p.expression, "curious")

    def test_no_tag_passes_through(self):
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["Hi", " there"]), "Hi there")
        self.assertEqual(p.expression, "neutral")

    def test_irritated_tag(self):
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["[irri", "tated] Fine. Again."]), "Fine. Again.")
        self.assertEqual(p.expression, "irritated")

    def test_unknown_word_tag_is_dropped(self):
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["[angry] no"]), "no")
        self.assertEqual(p.expression, "neutral")

    def test_a_tool_value_used_as_a_tag_is_dropped(self):
        # Seen live 2026-12-02 after led_strip_set {"white":"soft"}: the model filled the
        # tag with the value it had just set, and "[soft] Set to soft white." was shown
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["[so", "ft] Set", " to soft white."]), "Set to soft white.")
        self.assertEqual(p.expression, "neutral")

    def test_an_echoed_turn_stamp_is_dropped_and_the_tag_after_it_read(self):
        # Seen live 2026-11-28: the model copied the stamp on Tudor's messages
        p = ExpressionTagParser()
        text = "[12:29 AM \u00b7 BANTER] [happy] Late night for a chat, sir."
        self.assertEqual(feed_all(p, [text]), "Late night for a chat, sir.")
        self.assertEqual(p.expression, "happy")

    def test_an_echoed_turn_stamp_with_the_day_is_dropped_and_the_tag_read(self):
        p = ExpressionTagParser()
        text = "[10:32 PM \u00b7 Thu 3 Dec 2026 \u00b7 BANTER] [happy] Friday at ten, sir."
        self.assertEqual(feed_all(p, [text]), "Friday at ten, sir.")
        self.assertEqual(p.expression, "happy")

    def test_an_echoed_turn_stamp_split_across_pieces(self):
        p = ExpressionTagParser()
        self.assertEqual(p.feed("[12:30 AM \u00b7 FO"), "")
        self.assertEqual(p.feed("CUS] [foc"), "")
        self.assertEqual(p.feed("used] Yes."), "Yes.")
        self.assertEqual(p.expression, "focused")

    def test_a_dated_turn_stamp_in_small_pieces_is_dropped_and_the_tag_read(self):
        # The dated stamp is 37 chars: longer than the old hold-back limit, so in pieces it
        # was given up on and spoken, and the [happy] after it shown as text
        text = "[10:32 PM \u00b7 Thu 3 Dec 2026 \u00b7 BANTER] [happy] hi"
        for size in (1, 4):
            p = ExpressionTagParser()
            pieces = [text[i:i + size] for i in range(0, len(text), size)]
            # (the space after the tag may come in its own piece; the agent strips it)
            self.assertEqual(feed_all(p, pieces).lstrip(), "hi", size)
            self.assertEqual(p.expression, "happy", size)

    def test_an_echoed_turn_stamp_without_a_tag(self):
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, ["[12:30 AM \u00b7 BANTER] Understood."]), "Understood.")
        self.assertEqual(p.expression, "neutral")

    def test_brackets_that_are_not_a_word_or_a_stamp_are_kept(self):
        for text in ["[this is not] a tag", "[1] first, then [2]", "[TODO: soft] later"]:
            p = ExpressionTagParser()
            self.assertEqual(feed_all(p, [text]), text)
            self.assertEqual(p.expression, "neutral")

    def test_long_bracket_gives_up(self):
        p = ExpressionTagParser()
        text = "[this is not a tag at all"
        self.assertEqual(feed_all(p, [text]), text)
        self.assertEqual(p.expression, "neutral")

    def test_flush_releases_unclosed_short_reply(self):
        p = ExpressionTagParser()
        self.assertEqual(p.feed("[ok"), "")
        self.assertEqual(p.flush(), "[ok")

    def test_whitespace_only_is_held(self):
        p = ExpressionTagParser()
        self.assertEqual(p.feed("  "), "")
        self.assertEqual(p.feed("[focused]Done."), "Done.")
        self.assertEqual(p.expression, "focused")


if __name__ == "__main__":
    unittest.main()


class DropRepeatsTests(unittest.TestCase):
    def test_drops_sentences_already_said(self):
        from streaming import drop_repeats
        said = "I'm assuming you meant heavy. Here we go!"
        self.assertEqual(drop_repeats("Waiting for the End is playing. I'm assuming you meant heavy.", said),
                         "Waiting for the End is playing.")
        self.assertEqual(drop_repeats("here we go", said), "")  # case and punctuation aside
        self.assertEqual(drop_repeats("Something new.", said), "Something new.")
        self.assertEqual(drop_repeats("Anything.", ""), "Anything.")


class HiddenChannelFilterTests(unittest.TestCase):
    """Gemma sometimes opens its hidden thinking channel even with reasoning off, and LM
    Studio passes it through as content (seen live: "<|channel>[happy] Playing Kenny
    Loggins. way back in the 80s, right? way back. (Wait, I'll just play it.)" on screen)."""

    def run_filter(self, pieces):
        from streaming import HiddenChannelFilter
        f = HiddenChannelFilter()
        return "".join(f.feed(p) for p in pieces) + f.flush()

    def test_unclosed_channel_is_dropped(self):
        self.assertEqual(self.run_filter(
            ["<|channel>", "[happy] Playing Kenny Loggins. way back in the 80s, right?",
             " (Wait, I'll just play it.)"]), "")

    def test_text_after_a_closed_channel_is_kept(self):
        out = self.run_filter(["<|channel>thought\nhe wants music<channel|>", "[happy] On it."])
        self.assertEqual(out, "[happy] On it.")
        p = ExpressionTagParser()
        self.assertEqual(feed_all(p, [out]), "On it.")
        self.assertEqual(p.expression, "happy")

    def test_markers_split_across_pieces(self):
        self.assertEqual(self.run_filter(["[neutral] Sure.<|chan", "nel>secret<chan", "nel|> Done."]),
                         "[neutral] Sure. Done.")

    def test_ordinary_angle_brackets_pass(self):
        self.assertEqual(self.run_filter(["5 <", " 6 and <b> is fine <", "|"]), "5 < 6 and <b> is fine <|")
