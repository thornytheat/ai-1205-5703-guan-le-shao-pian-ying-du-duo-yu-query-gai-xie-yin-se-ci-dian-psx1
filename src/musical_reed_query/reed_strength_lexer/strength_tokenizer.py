"""Character-aligned multilingual NFKC tokenizer for woodwind reed queries."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .contracts import (
    BrandLexeme,
    LexedQuery,
    LexedSpan,
    LexicalAnomalyFlag,
    TokenCategory,
)

UNICODE_FRACTIONS: dict[str, str] = {
    "¼": ".25",
    "½": ".5",
    "¾": ".75",
    "⅓": ".333",
    "⅔": ".667",
}

DEFAULT_LEXICON: tuple[BrandLexeme, ...] = (
    # Brands (EN / FR / DE / ZH)
    BrandLexeme("d'addario", TokenCategory.BRAND, "daddario", "en"),
    BrandLexeme("daddario", TokenCategory.BRAND, "daddario", "en"),
    BrandLexeme("达达里奥", TokenCategory.BRAND, "daddario", "zh"),
    BrandLexeme("vandoren", TokenCategory.BRAND, "vandoren", "en"),
    BrandLexeme("弯德林", TokenCategory.BRAND, "vandoren", "zh"),
    BrandLexeme("旺多伦", TokenCategory.BRAND, "vandoren", "zh"),
    BrandLexeme("gonzalez", TokenCategory.BRAND, "gonzalez", "en"),
    BrandLexeme("冈萨雷斯", TokenCategory.BRAND, "gonzalez", "zh"),
    BrandLexeme("rico", TokenCategory.BRAND, "rico", "en"),
    BrandLexeme("瑞柯", TokenCategory.BRAND, "rico", "zh"),
    # Cuts
    BrandLexeme("reserve classic", TokenCategory.CUT, "reserve_classic", "en"),
    BrandLexeme("traditional", TokenCategory.CUT, "traditional", "en"),
    BrandLexeme("traditionnel", TokenCategory.CUT, "traditional", "fr"),
    BrandLexeme("tradition", TokenCategory.CUT, "traditional", "de"),
    BrandLexeme("传统蓝盒", TokenCategory.CUT, "traditional", "zh"),
    BrandLexeme("蓝盒", TokenCategory.CUT, "traditional", "zh"),
    BrandLexeme("java green", TokenCategory.CUT, "java_green", "en"),
    BrandLexeme("java", TokenCategory.CUT, "java_green", "en"),
    BrandLexeme("v12", TokenCategory.CUT, "v12", "en"),
    BrandLexeme("v.12", TokenCategory.CUT, "v12", "en"),
    BrandLexeme("银盒", TokenCategory.CUT, "v12", "zh"),
    BrandLexeme("v21", TokenCategory.CUT, "v21", "en"),
    BrandLexeme("reserve", TokenCategory.CUT, "reserve", "en"),
    BrandLexeme("royal", TokenCategory.CUT, "royal", "en"),
    BrandLexeme("orange", TokenCategory.CUT, "orange", "en"),
    BrandLexeme("classic", TokenCategory.CUT, "classic", "en"),
    BrandLexeme("fof", TokenCategory.CUT, "fof", "en"),
    BrandLexeme("gd", TokenCategory.CUT, "gd", "en"),
    # Instruments (FR / DE / EN / ZH)
    BrandLexeme("clarinette sib", TokenCategory.INSTRUMENT, "bb_clarinet", "fr"),
    BrandLexeme("bb clarinet", TokenCategory.INSTRUMENT, "bb_clarinet", "en"),
    BrandLexeme("b-klarinette", TokenCategory.INSTRUMENT, "bb_clarinet", "de"),
    BrandLexeme("klarinette", TokenCategory.INSTRUMENT, "bb_clarinet", "de"),
    BrandLexeme("clarinette", TokenCategory.INSTRUMENT, "bb_clarinet", "fr"),
    BrandLexeme("clarinet", TokenCategory.INSTRUMENT, "bb_clarinet", "en"),
    BrandLexeme("降b调单簧管", TokenCategory.INSTRUMENT, "bb_clarinet", "zh"),
    BrandLexeme("单簧管", TokenCategory.INSTRUMENT, "bb_clarinet", "zh"),
    BrandLexeme("黑管", TokenCategory.INSTRUMENT, "bb_clarinet", "zh"),
    BrandLexeme("saxophone alto", TokenCategory.INSTRUMENT, "alto_sax", "fr"),
    BrandLexeme("altsaxophon", TokenCategory.INSTRUMENT, "alto_sax", "de"),
    BrandLexeme("alto sax", TokenCategory.INSTRUMENT, "alto_sax", "en"),
    BrandLexeme("中音萨克斯", TokenCategory.INSTRUMENT, "alto_sax", "zh"),
    BrandLexeme("tenor sax", TokenCategory.INSTRUMENT, "tenor_sax", "en"),
    BrandLexeme("tenorsaxophon", TokenCategory.INSTRUMENT, "tenor_sax", "de"),
    BrandLexeme("次中音萨克斯", TokenCategory.INSTRUMENT, "tenor_sax", "zh"),
    # Facing & timbre hints
    BrandLexeme("medium_long", TokenCategory.FACING, "medium_long", "en"),
    BrandLexeme("medium long", TokenCategory.FACING, "medium_long", "en"),
    BrandLexeme("moyen", TokenCategory.FACING, "medium", "fr"),
    BrandLexeme("mittel", TokenCategory.FACING, "medium", "de"),
    BrandLexeme("medium", TokenCategory.FACING, "medium", "en"),
    BrandLexeme("long", TokenCategory.FACING, "long", "en"),
    BrandLexeme("short", TokenCategory.FACING, "short", "en"),
    BrandLexeme("symphonic", TokenCategory.TIMBRE_HINT, "symphonic_centered", "en"),
    BrandLexeme("bright", TokenCategory.TIMBRE_HINT, "bright_projecting", "en"),
    BrandLexeme("dark", TokenCategory.TIMBRE_HINT, "dark_warm", "en"),
    BrandLexeme("warm", TokenCategory.TIMBRE_HINT, "dark_warm", "en"),
    BrandLexeme("jazz", TokenCategory.TIMBRE_HINT, "bright_projecting", "en"),
    BrandLexeme("浑厚", TokenCategory.TIMBRE_HINT, "dark_warm", "zh"),
    BrandLexeme("明亮", TokenCategory.TIMBRE_HINT, "bright_projecting", "zh"),
)


@dataclass(frozen=True)
class AlignedBuffer:
    """Holds folded text together with exact mapping back to raw char and UTF-8 byte spans."""

    raw_text: str
    folded_text: str
    char_spans: tuple[tuple[int, int], ...]
    utf8_prefix_bytes: tuple[int, ...]
    flags: tuple[LexicalAnomalyFlag, ...]

    def slice_raw(self, folded_start: int, folded_end: int) -> tuple[str, int, int, int, int]:
        if folded_start >= folded_end or not self.char_spans:
            return ("", 0, 0, 0, 0)
        orig_start = self.char_spans[folded_start][0]
        orig_end = self.char_spans[folded_end - 1][1]
        b_start = self.utf8_prefix_bytes[orig_start]
        b_end = self.utf8_prefix_bytes[orig_end]
        return (self.raw_text[orig_start:orig_end], orig_start, orig_end, b_start, b_end)


def build_aligned_buffer(raw_text: str) -> AlignedBuffer:
    """Fold NFKC/fullwidth/combining marks/fractions while preserving exact raw character offsets."""
    if not raw_text:
        return AlignedBuffer("", "", (), (0,), (LexicalAnomalyFlag.EMPTY_INPUT,))

    prefix_bytes: list[int] = [0]
    acc = 0
    for ch in raw_text:
        acc += len(ch.encode("utf-8"))
        prefix_bytes.append(acc)

    clusters: list[tuple[int, int]] = []
    idx = 0
    n = len(raw_text)
    while idx < n:
        end = idx + 1
        while end < n and (unicodedata.category(raw_text[end]).startswith("M") or "\ufe00" <= raw_text[end] <= "\ufe0f"):
            end += 1
        clusters.append((idx, end))
        idx = end

    folded_chars: list[str] = []
    char_spans: list[tuple[int, int]] = []
    flags: list[LexicalAnomalyFlag] = []

    def add_flag(flag: LexicalAnomalyFlag) -> None:
        if flag not in flags:
            flags.append(flag)

    for c_start, c_end in clusters:
        cluster = raw_text[c_start:c_end]
        if len(cluster) > 1:
            add_flag(LexicalAnomalyFlag.COMBINING_MARKS_FOLDED)

        if cluster in UNICODE_FRACTIONS:
            add_flag(LexicalAnomalyFlag.UNICODE_FRACTION_EXPANDED)
            rep = UNICODE_FRACTIONS[cluster]
            for out_ch in rep:
                folded_chars.append(out_ch)
                char_spans.append((c_start, c_end))
            continue

        # Detect fullwidth ASCII range (FF01..FF5E) and fullwidth space
        if any(0xFF01 <= ord(ch) <= 0xFF5E or ord(ch) == 0x3000 for ch in cluster):
            add_flag(LexicalAnomalyFlag.FULLWIDTH_NORMALIZED)

        nfkc = unicodedata.normalize("NFKC", cluster)
        decomposed = unicodedata.normalize("NFD", nfkc)
        base_pieces: list[str] = []
        for sub_ch in decomposed:
            cat = unicodedata.category(sub_ch)
            if cat.startswith("M"):
                add_flag(LexicalAnomalyFlag.COMBINING_MARKS_FOLDED)
                continue
            if sub_ch in UNICODE_FRACTIONS:
                add_flag(LexicalAnomalyFlag.UNICODE_FRACTION_EXPANDED)
                base_pieces.append(UNICODE_FRACTIONS[sub_ch])
            elif cat in {"So"} or ord(sub_ch) >= 0x1F000:
                add_flag(LexicalAnomalyFlag.EMOJI_OR_SYMBOL_SKIPPED)
                base_pieces.append(" ")
            else:
                base_pieces.append(sub_ch.lower())

        # Handle NFKC expansion of fractions such as ½ -> "1⁄2"
        joined = "".join(base_pieces).replace("⁄", "/")
        if not joined:
            joined = " "
        for out_ch in joined:
            folded_chars.append(out_ch)
            char_spans.append((c_start, c_end))

    return AlignedBuffer(
        raw_text=raw_text,
        folded_text="".join(folded_chars),
        char_spans=tuple(char_spans),
        utf8_prefix_bytes=tuple(prefix_bytes),
        flags=tuple(flags),
    )


_LOT_RE = re.compile(r"\blot-[a-z0-9]{2,6}-[a-z0-9]{2,8}\b", re.IGNORECASE)
_ZH_HALF_STRENGTH_RE = re.compile(r"(?<!\d)(\d)\s*号\s*半")
_ZH_INT_STRENGTH_RE = re.compile(r"(?<!\d)(\d(?:\.\d+)?)\s*号")
_NUM_STRENGTH_RE = re.compile(
    r"(?:(?:force|staerke|starke|strength|size|#)\s*)?(?<![a-z0-9.])(\d(?:\.\d{1,2})?)(\+)?(?![a-z0-9.])"
)


def _is_word_boundary(text: str, start: int, end: int) -> bool:
    left_ok = start == 0 or not text[start - 1].isascii() or not text[start - 1].isalnum()
    right_ok = end == len(text) or not text[end].isascii() or not text[end].isalnum()
    return left_ok and right_ok


def _infer_language(raw_text: str, spans: list[LexedSpan], lexicon_map: dict[str, BrandLexeme]) -> str:
    if any("\u4e00" <= ch <= "\u9fff" for ch in raw_text):
        return "zh"
    lowered = raw_text.lower()
    if "clarinette" in lowered or "anche" in lowered or "bec " in lowered:
        return "fr"
    if "klarinette" in lowered or "blatt" in lowered or "stärke" in lowered or "staerke" in lowered or "für" in lowered:
        return "de"
    for sp in spans:
        entry = lexicon_map.get(sp.raw_slice.lower())
        if entry and entry.language_hint in {"fr", "de", "zh"}:
            return entry.language_hint
    return "en"


def tokenize_reed_query(
    raw_text: str,
    lexicon: tuple[BrandLexeme, ...] = DEFAULT_LEXICON,
) -> LexedQuery:
    """Tokenize a multilingual reed query while keeping exact raw character and byte offsets."""
    buf = build_aligned_buffer(raw_text)
    folded = buf.folded_text
    if not folded.strip():
        return LexedQuery(
            raw_text=raw_text,
            folded_text=folded,
            detected_language="unknown",
            brand=None,
            cut=None,
            instrument=None,
            strength_value=None,
            lot_codes=(),
            timbre_hints=(),
            facing_hint=None,
            spans=(),
            flags=buf.flags,
        )

    flags = list(buf.flags)
    occupied: list[tuple[int, int]] = []
    spans: list[LexedSpan] = []

    def overlaps(s: int, e: int) -> bool:
        return any(not (e <= os or s >= oe) for os, oe in occupied)

    # 1. Lot codes first so digits inside lot IDs are not misread as reed strengths
    lot_codes: list[str] = []
    for match in _LOT_RE.finditer(folded):
        s, e = match.span()
        raw_slice, cs, ce, bs, be = buf.slice_raw(s, e)
        code = raw_slice.upper()
        lot_codes.append(code)
        occupied.append((s, e))
        spans.append(
            LexedSpan(
                category=TokenCategory.LOT_CODE,
                canonical=code,
                raw_slice=raw_slice,
                char_start=cs,
                char_end=ce,
                utf8_byte_start=bs,
                utf8_byte_end=be,
            )
        )

    # 2. Longest-match lexicon scan
    sorted_entries = sorted(lexicon, key=lambda item: len(item.alias), reverse=True)
    lex_map = {item.alias: item for item in lexicon}
    for entry in sorted_entries:
        alias = entry.alias
        pos = 0
        while True:
            idx = folded.find(alias, pos)
            if idx == -1:
                break
            end = idx + len(alias)
            pos = end
            if overlaps(idx, end):
                continue
            if alias.isascii() and not _is_word_boundary(folded, idx, end):
                continue
            raw_slice, cs, ce, bs, be = buf.slice_raw(idx, end)
            occupied.append((idx, end))
            spans.append(
                LexedSpan(
                    category=entry.category,
                    canonical=entry.canonical,
                    raw_slice=raw_slice,
                    char_start=cs,
                    char_end=ce,
                    utf8_byte_start=bs,
                    utf8_byte_end=be,
                )
            )

    # 3. Strength extraction (Chinese half-strength -> Chinese int -> Arabic float/fraction)
    strength_value: float | None = None
    for regex, is_zh_half in ((_ZH_HALF_STRENGTH_RE, True), (_ZH_INT_STRENGTH_RE, False)):
        for match in regex.finditer(folded):
            s, e = match.span()
            if overlaps(s, e):
                continue
            val = float(match.group(1)) + (0.5 if is_zh_half else 0.0)
            if 1.0 <= val <= 5.5:
                raw_slice, cs, ce, bs, be = buf.slice_raw(s, e)
                occupied.append((s, e))
                strength_value = strength_value if strength_value is not None else round(val, 3)
                spans.append(
                    LexedSpan(
                        category=TokenCategory.STRENGTH,
                        canonical=f"{val:.2f}".rstrip("0").rstrip("."),
                        raw_slice=raw_slice,
                        char_start=cs,
                        char_end=ce,
                        utf8_byte_start=bs,
                        utf8_byte_end=be,
                        numeric_value=round(val, 3),
                    )
                )

    for match in _NUM_STRENGTH_RE.finditer(folded):
        s, e = match.span(1)
        full_e = match.end(0)
        if overlaps(s, full_e):
            continue
        val = float(match.group(1))
        has_plus = bool(match.group(2))
        if has_plus:
            val += 0.15
            if LexicalAnomalyFlag.AMBIGUOUS_STRENGTH_PLUS not in flags:
                flags.append(LexicalAnomalyFlag.AMBIGUOUS_STRENGTH_PLUS)
        if 1.0 <= val <= 5.5:
            raw_slice, cs, ce, bs, be = buf.slice_raw(s, full_e)
            occupied.append((s, full_e))
            strength_value = strength_value if strength_value is not None else round(val, 3)
            spans.append(
                LexedSpan(
                    category=TokenCategory.STRENGTH,
                    canonical=f"{val:.2f}".rstrip("0").rstrip("."),
                    raw_slice=raw_slice,
                    char_start=cs,
                    char_end=ce,
                    utf8_byte_start=bs,
                    utf8_byte_end=be,
                    numeric_value=round(val, 3),
                )
            )

    spans.sort(key=lambda sp: (sp.char_start, sp.char_end))

    def first_canonical(cat: TokenCategory) -> str | None:
        for sp in spans:
            if sp.category == cat:
                return sp.canonical
        return None

    timbre_hints = tuple(
        dict.fromkeys(sp.canonical for sp in spans if sp.category == TokenCategory.TIMBRE_HINT)
    )
    lang = _infer_language(raw_text, spans, lex_map)

    return LexedQuery(
        raw_text=raw_text,
        folded_text=folded,
        detected_language=lang,
        brand=first_canonical(TokenCategory.BRAND),
        cut=first_canonical(TokenCategory.CUT),
        instrument=first_canonical(TokenCategory.INSTRUMENT),
        strength_value=strength_value,
        lot_codes=tuple(lot_codes),
        timbre_hints=timbre_hints,
        facing_hint=first_canonical(TokenCategory.FACING),
        spans=tuple(spans),
        flags=tuple(flags),
    )
