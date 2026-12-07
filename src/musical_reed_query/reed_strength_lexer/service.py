"""Public service facade for M1 multilingual reed strength lexical analysis."""

from __future__ import annotations

from .contracts import BrandLexeme, LexedQuery
from .strength_tokenizer import DEFAULT_LEXICON, tokenize_reed_query


class ReedStrengthLexerService:
    """Stateless lexical analysis service supporting custom brand/cut alias injection."""

    def __init__(self, extra_lexicon: tuple[BrandLexeme, ...] = ()) -> None:
        self._lexicon: tuple[BrandLexeme, ...] = DEFAULT_LEXICON + extra_lexicon

    def analyze(self, raw_query: str) -> LexedQuery:
        """Tokenize a raw multilingual query and return aligned UTF-8 character/byte spans."""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")
        return tokenize_reed_query(raw_query, lexicon=self._lexicon)

    def verify_span_alignment(self, lexed: LexedQuery) -> bool:
        """Verify every extracted span slices identically back to the original raw text."""
        for span in lexed.spans:
            if lexed.raw_text[span.char_start : span.char_end] != span.raw_slice:
                return False
            raw_bytes = lexed.raw_text.encode("utf-8")
            if raw_bytes[span.utf8_byte_start : span.utf8_byte_end].decode("utf-8") != span.raw_slice:
                return False
        return True
