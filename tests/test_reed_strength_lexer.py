"""Unit tests for M1 reed_strength_lexer including  UTF-8/NFKC offset alignment."""

from __future__ import annotations

import unittest
import unicodedata

from musical_reed_query.reed_strength_lexer import (
    LexicalAnomalyFlag,
    ReedStrengthLexerService,
    TokenCategory,
)


class TestReedStrengthLexer(unittest.TestCase):
    """Contract and boundary tests for multilingual reed strength tokenization."""

    def setUp(self) -> None:
        self.svc = ReedStrengthLexerService()

    def test_french_fraction_and_emoji_exact_offsets(self) -> None:
        """Verify NFKC fraction expansion and emoji do not corrupt raw char/byte spans."""
        raw = "🎶 Anche Vandoren V12 force 3½ clarinette Sib"
        lexed = self.svc.analyze(raw)
        self.assertEqual(lexed.detected_language, "fr")
        self.assertEqual(lexed.brand, "vandoren")
        self.assertEqual(lexed.cut, "v12")
        self.assertEqual(lexed.instrument, "bb_clarinet")
        self.assertAlmostEqual(lexed.strength_value or 0.0, 3.5, places=3)
        self.assertTrue(self.svc.verify_span_alignment(lexed))
        self.assertIn(LexicalAnomalyFlag.UNICODE_FRACTION_EXPANDED, lexed.flags)
        self.assertIn(LexicalAnomalyFlag.EMOJI_OR_SYMBOL_SKIPPED, lexed.flags)

        strength_spans = [s for s in lexed.spans if s.category == TokenCategory.STRENGTH]
        self.assertEqual(len(strength_spans), 1)
        sp = strength_spans[0]
        self.assertEqual(raw[sp.char_start : sp.char_end], "3½")
        self.assertGreater(sp.utf8_byte_start, sp.char_start)

    def test_anti_naive_nfkc_combining_marks_and_fullwidth(self) -> None:
        """Naive pre-NFKC shifts offsets; aligned buffer preserves combining marks and fullwidth."""
        raw = "Blatt Vandoren Sta\u0308rke ３．５ B-Klarinette cafe\u0301"
        # Naive NFKC collapses "a\u0308" (len 2) into "ä" (len 1), shifting later indices!
        naive_norm = unicodedata.normalize("NFKC", raw).lower()
        self.assertLess(len(naive_norm), len(raw))

        lexed = self.svc.analyze(raw)
        self.assertTrue(self.svc.verify_span_alignment(lexed))
        self.assertIn(LexicalAnomalyFlag.COMBINING_MARKS_FOLDED, lexed.flags)
        self.assertIn(LexicalAnomalyFlag.FULLWIDTH_NORMALIZED, lexed.flags)
        self.assertAlmostEqual(lexed.strength_value or 0.0, 3.5, places=3)
        inst_span = next(s for s in lexed.spans if s.category == TokenCategory.INSTRUMENT)
        self.assertEqual(raw[inst_span.char_start : inst_span.char_end], "B-Klarinette")

    def test_chinese_half_strength_and_emoji(self) -> None:
        raw = "降B调单簧管哨片 弯德林银盒3号半 🎷"
        lexed = self.svc.analyze(raw)
        self.assertEqual(lexed.detected_language, "zh")
        self.assertEqual(lexed.brand, "vandoren")
        self.assertEqual(lexed.cut, "v12")
        self.assertEqual(lexed.instrument, "bb_clarinet")
        self.assertAlmostEqual(lexed.strength_value or 0.0, 3.5, places=3)
        self.assertTrue(self.svc.verify_span_alignment(lexed))

    def test_plus_strength_and_lot_code_separation(self) -> None:
        raw = "Rico Royal 2.5+ alto sax LOT-RR-2022Q1"
        lexed = self.svc.analyze(raw)
        self.assertEqual(lexed.brand, "rico")
        self.assertEqual(lexed.cut, "royal")
        self.assertEqual(lexed.instrument, "alto_sax")
        self.assertAlmostEqual(lexed.strength_value or 0.0, 2.65, places=3)
        self.assertEqual(lexed.lot_codes, ("LOT-RR-2022Q1",))
        self.assertIn(LexicalAnomalyFlag.AMBIGUOUS_STRENGTH_PLUS, lexed.flags)
        self.assertTrue(self.svc.verify_span_alignment(lexed))

    def test_empty_and_whitespace_input(self) -> None:
        empty_res = self.svc.analyze("")
        self.assertIn(LexicalAnomalyFlag.EMPTY_INPUT, empty_res.flags)
        self.assertEqual(empty_res.spans, ())
        ws_res = self.svc.analyze("   \t\n  ")
        self.assertIsNone(ws_res.brand)
        self.assertEqual(ws_res.spans, ())

    def test_ood_non_woodwind_query_yields_no_reed_tokens(self) -> None:
        raw = "Vincent Bach 3C silver trumpet mouthpiece"
        lexed = self.svc.analyze(raw)
        self.assertIsNone(lexed.brand)
        self.assertIsNone(lexed.cut)
        self.assertIsNone(lexed.instrument)
        self.assertTrue(self.svc.verify_span_alignment(lexed))


if __name__ == "__main__":
    unittest.main()
