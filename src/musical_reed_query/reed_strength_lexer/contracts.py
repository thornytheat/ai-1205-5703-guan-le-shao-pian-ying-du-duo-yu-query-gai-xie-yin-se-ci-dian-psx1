"""Explicit data contracts for multilingual reed query tokenization and span tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TokenCategory(str, Enum):
    """Semantic categories extracted from multilingual reed search queries."""

    BRAND = "BRAND"
    CUT = "CUT"
    INSTRUMENT = "INSTRUMENT"
    STRENGTH = "STRENGTH"
    LOT_CODE = "LOT_CODE"
    FACING = "FACING"
    TIMBRE_HINT = "TIMBRE_HINT"


class LexicalAnomalyFlag(str, Enum):
    """Input normalization diagnostics surfaced during character alignment."""

    EMPTY_INPUT = "EMPTY_INPUT"
    COMBINING_MARKS_FOLDED = "COMBINING_MARKS_FOLDED"
    FULLWIDTH_NORMALIZED = "FULLWIDTH_NORMALIZED"
    UNICODE_FRACTION_EXPANDED = "UNICODE_FRACTION_EXPANDED"
    EMOJI_OR_SYMBOL_SKIPPED = "EMOJI_OR_SYMBOL_SKIPPED"
    AMBIGUOUS_STRENGTH_PLUS = "AMBIGUOUS_STRENGTH_PLUS"


@dataclass(frozen=True)
class BrandLexeme:
    """Canonical lexicon entry mapping a multilingual alias to a canonical tag."""

    alias: str
    category: TokenCategory
    canonical: str
    language_hint: str


@dataclass(frozen=True)
class LexedSpan:
    """Extracted token with both raw Python char offsets and UTF-8 byte offsets."""

    category: TokenCategory
    canonical: str
    raw_slice: str
    char_start: int
    char_end: int
    utf8_byte_start: int
    utf8_byte_end: int
    numeric_value: float | None = None
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "canonical": self.canonical,
            "raw_slice": self.raw_slice,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "utf8_byte_start": self.utf8_byte_start,
            "utf8_byte_end": self.utf8_byte_end,
            "numeric_value": self.numeric_value,
            "confidence": round(self.confidence, 4),
        }


@dataclass(frozen=True)
class LexedQuery:
    """Complete lexical analysis output for a player query."""

    raw_text: str
    folded_text: str
    detected_language: str
    brand: str | None
    cut: str | None
    instrument: str | None
    strength_value: float | None
    lot_codes: tuple[str, ...]
    timbre_hints: tuple[str, ...]
    facing_hint: str | None
    spans: tuple[LexedSpan, ...]
    flags: tuple[LexicalAnomalyFlag, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "folded_text": self.folded_text,
            "detected_language": self.detected_language,
            "brand": self.brand,
            "cut": self.cut,
            "instrument": self.instrument,
            "strength_value": self.strength_value,
            "lot_codes": list(self.lot_codes),
            "timbre_hints": list(self.timbre_hints),
            "facing_hint": self.facing_hint,
            "spans": [s.to_dict() for s in self.spans],
            "flags": [f.value for f in self.flags],
        }
