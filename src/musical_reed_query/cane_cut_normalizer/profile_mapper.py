"""Piecewise-linear cross-brand stiffness calibration and mouthpiece tip-opening physics."""

from __future__ import annotations

import math

from .contracts import (
    CaneCutStyle,
    CutDiagnosticCode,
    CutGeometrySpec,
    FacingLength,
    NormalizedCaneProfile,
    StrengthBand,
)

CUT_SPECS: tuple[CutGeometrySpec, ...] = (
    CutGeometrySpec(
        brand="vandoren",
        cut="traditional",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.09,
        heart_thickness_mm=2.80,
        strength_anchors=((1.5, 1.50), (2.0, 2.00), (2.5, 2.50), (3.0, 3.00), (3.5, 3.50), (4.0, 4.00), (5.0, 4.95)),
    ),
    CutGeometrySpec(
        brand="vandoren",
        cut="v12",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM_LONG,
        tip_thickness_mm=0.10,
        heart_thickness_mm=3.15,
        strength_anchors=((2.5, 2.34), (3.0, 2.82), (3.5, 3.26), (4.0, 3.74), (4.5, 4.18)),
    ),
    CutGeometrySpec(
        brand="vandoren",
        cut="v21",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.UNFILED,
        facing_default=FacingLength.LONG,
        tip_thickness_mm=0.10,
        heart_thickness_mm=3.05,
        strength_anchors=((2.5, 2.40), (3.0, 2.88), (3.5, 3.34), (4.0, 3.82), (4.5, 4.26)),
    ),
    CutGeometrySpec(
        brand="daddario",
        cut="reserve",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.095,
        heart_thickness_mm=2.92,
        strength_anchors=((2.0, 1.98), (2.5, 2.46), (3.0, 2.95), (3.5, 3.40), (4.0, 3.88)),
    ),
    CutGeometrySpec(
        brand="daddario",
        cut="reserve_classic",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.105,
        heart_thickness_mm=3.10,
        strength_anchors=((2.5, 2.44), (3.0, 2.92), (3.5, 3.38), (4.0, 3.86), (4.5, 4.30)),
    ),
    CutGeometrySpec(
        brand="gonzalez",
        cut="fof",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM_LONG,
        tip_thickness_mm=0.095,
        heart_thickness_mm=2.90,
        strength_anchors=((2.5, 2.40), (3.0, 2.88), (3.25, 3.12), (3.5, 3.36), (4.0, 3.84)),
    ),
    CutGeometrySpec(
        brand="gonzalez",
        cut="gd",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.HYBRID,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.10,
        heart_thickness_mm=3.00,
        strength_anchors=((2.5, 2.38), (3.0, 2.84), (3.5, 3.30), (4.0, 3.78)),
    ),
    CutGeometrySpec(
        brand="rico",
        cut="orange",
        instrument="bb_clarinet",
        cut_style=CaneCutStyle.UNFILED,
        facing_default=FacingLength.MEDIUM_LONG,
        tip_thickness_mm=0.085,
        heart_thickness_mm=2.55,
        strength_anchors=((1.5, 1.32), (2.0, 1.74), (2.5, 2.18), (3.0, 2.60), (3.5, 3.04)),
    ),
    CutGeometrySpec(
        brand="rico",
        cut="royal",
        instrument="alto_sax",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.095,
        heart_thickness_mm=2.70,
        strength_anchors=((1.5, 1.42), (2.0, 1.85), (2.5, 2.30), (3.0, 2.75), (3.5, 3.20)),
    ),
    CutGeometrySpec(
        brand="vandoren",
        cut="traditional",
        instrument="alto_sax",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.09,
        heart_thickness_mm=2.85,
        strength_anchors=((1.5, 1.52), (2.0, 2.02), (2.5, 2.52), (3.0, 3.02), (3.5, 3.52), (4.0, 4.00)),
    ),
    CutGeometrySpec(
        brand="vandoren",
        cut="java_green",
        instrument="alto_sax",
        cut_style=CaneCutStyle.UNFILED,
        facing_default=FacingLength.LONG,
        tip_thickness_mm=0.11,
        heart_thickness_mm=2.65,
        strength_anchors=((2.0, 1.92), (2.5, 2.38), (3.0, 2.82), (3.5, 3.28)),
    ),
    CutGeometrySpec(
        brand="vandoren",
        cut="v12",
        instrument="alto_sax",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM_LONG,
        tip_thickness_mm=0.10,
        heart_thickness_mm=3.10,
        strength_anchors=((2.5, 2.38), (3.0, 2.86), (3.5, 3.34), (4.0, 3.80)),
    ),
    CutGeometrySpec(
        brand="gonzalez",
        cut="classic",
        instrument="alto_sax",
        cut_style=CaneCutStyle.FILED,
        facing_default=FacingLength.MEDIUM,
        tip_thickness_mm=0.095,
        heart_thickness_mm=2.80,
        strength_anchors=((2.0, 1.90), (2.5, 2.35), (3.0, 2.80), (3.5, 3.26)),
    ),
)

_SPEC_INDEX: dict[tuple[str, str, str], CutGeometrySpec] = {
    (spec.brand, spec.cut, spec.instrument): spec for spec in CUT_SPECS
}

_FACING_OFFSET_MM: dict[FacingLength, float] = {
    FacingLength.SHORT: -0.04,
    FacingLength.MEDIUM: 0.00,
    FacingLength.MEDIUM_LONG: 0.02,
    FacingLength.LONG: 0.04,
}


def piecewise_interpolate(anchors: tuple[tuple[float, float], ...], x: float) -> float:
    """Evaluate piecewise-linear curve with clamped linear extrapolation at endpoints."""
    if len(anchors) == 1:
        return anchors[0][1]
    if x <= anchors[0][0]:
        x0, y0 = anchors[0]
        x1, y1 = anchors[1]
        slope = (y1 - y0) / (x1 - x0)
        return y0 + slope * (x - x0)
    if x >= anchors[-1][0]:
        x0, y0 = anchors[-2]
        x1, y1 = anchors[-1]
        slope = (y1 - y0) / (x1 - x0)
        return y1 + slope * (x - x1)
    for idx in range(len(anchors) - 1):
        x0, y0 = anchors[idx]
        x1, y1 = anchors[idx + 1]
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return anchors[-1][1]


def classify_strength_band(stiffness_index: float) -> StrengthBand:
    """Bucket continuous stiffness into non-overlapping discrete strength bands."""
    if stiffness_index < 2.25:
        return StrengthBand.SOFT
    if stiffness_index < 2.75:
        return StrengthBand.MEDIUM_SOFT
    if stiffness_index < 3.25:
        return StrengthBand.MEDIUM
    if stiffness_index < 3.75:
        return StrengthBand.MEDIUM_HARD
    return StrengthBand.HARD


def compute_compatible_tip_range(
    instrument: str,
    stiffness_index: float,
    facing: FacingLength,
) -> tuple[float, float]:
    """Derive compatible mouthpiece tip opening range (mm) from reed stiffness and facing length."""
    facing_shift = _FACING_OFFSET_MM.get(facing, 0.0)
    if instrument == "alto_sax":
        center = 2.08 - 0.14 * (stiffness_index - 2.0) + facing_shift * 2.0
        half_width = 0.15
        return (max(1.35, center - half_width), min(2.35, center + half_width))
    if instrument == "tenor_sax":
        center = 2.45 - 0.15 * (stiffness_index - 2.0) + facing_shift * 2.0
        half_width = 0.17
        return (max(1.70, center - half_width), min(2.75, center + half_width))
    # Default: Bb Clarinet (typical 1.00 - 1.32 mm)
    center = 1.24 - 0.095 * (stiffness_index - 2.0) + facing_shift
    half_width = 0.06
    return (max(0.95, center - half_width), min(1.38, center + half_width))


def normalize_cane_profile(
    brand: str | None,
    cut: str | None,
    instrument: str | None,
    strength_value: float | None,
    *,
    mouthpiece_tip_mm: float | None = None,
    mouthpiece_facing: str | None = None,
) -> NormalizedCaneProfile:
    """Map raw query attributes to a calibrated cane profile and mouthpiece fit score."""
    diagnostics: list[CutDiagnosticCode] = []

    resolved_inst = instrument or "bb_clarinet"
    resolved_brand = brand or "vandoren"
    if brand is None:
        diagnostics.append(CutDiagnosticCode.DEFAULT_BRAND_ASSUMED)
    resolved_cut = cut or ("royal" if resolved_brand == "rico" and resolved_inst == "alto_sax" else "traditional")
    if cut is None:
        diagnostics.append(CutDiagnosticCode.DEFAULT_CUT_ASSUMED)

    raw_strength = strength_value if strength_value is not None else 3.0
    if strength_value is None:
        diagnostics.append(CutDiagnosticCode.DEFAULT_STRENGTH_ASSUMED)

    clamped_strength = min(5.5, max(1.0, raw_strength))
    if clamped_strength != raw_strength:
        diagnostics.append(CutDiagnosticCode.STRENGTH_CLAMPED)

    spec = _SPEC_INDEX.get((resolved_brand, resolved_cut, resolved_inst))
    if spec is None:
        # Fallback within same instrument to Vandoren Traditional baseline, marking unknown cut
        diagnostics.append(CutDiagnosticCode.UNKNOWN_BRAND_CUT)
        spec = _SPEC_INDEX.get(
            ("vandoren", "traditional", resolved_inst),
            _SPEC_INDEX[("vandoren", "traditional", "bb_clarinet")],
        )

    stiffness = piecewise_interpolate(spec.strength_anchors, clamped_strength)
    stiffness = max(1.0, min(5.2, stiffness))
    band = classify_strength_band(stiffness)

    try:
        facing = FacingLength(mouthpiece_facing) if mouthpiece_facing else spec.facing_default
    except ValueError:
        facing = spec.facing_default

    tip_min, tip_max = compute_compatible_tip_range(resolved_inst, stiffness, facing)
    fit_score = 1.0
    if mouthpiece_tip_mm is not None:
        mid = 0.5 * (tip_min + tip_max)
        half = max(0.01, 0.5 * (tip_max - tip_min))
        dist = abs(mouthpiece_tip_mm - mid)
        fit_score = math.exp(-0.5 * (dist / (half * 1.45)) ** 2)
        if mouthpiece_tip_mm > tip_max:
            diagnostics.append(CutDiagnosticCode.TIP_OPENING_TOO_OPEN)
        elif mouthpiece_tip_mm < tip_min:
            diagnostics.append(CutDiagnosticCode.TIP_OPENING_TOO_CLOSED)

    if not diagnostics:
        diagnostics.append(CutDiagnosticCode.OK)

    return NormalizedCaneProfile(
        brand=resolved_brand,
        cut=resolved_cut,
        instrument=resolved_inst,
        cut_style=spec.cut_style,
        label_strength=clamped_strength,
        stiffness_index=stiffness,
        stiffness_band=band,
        tip_thickness_mm=spec.tip_thickness_mm,
        heart_thickness_mm=spec.heart_thickness_mm,
        compatible_tip_min_mm=tip_min,
        compatible_tip_max_mm=tip_max,
        recommended_facing=facing,
        mouthpiece_fit_score=fit_score,
        diagnostics=tuple(diagnostics),
    )


def invert_stiffness_to_label(
    target_brand: str,
    target_cut: str,
    instrument: str,
    target_stiffness: float,
) -> float | None:
    """Invert a brand/cut calibration curve to recover equivalent manufacturer number."""
    spec = _SPEC_INDEX.get((target_brand, target_cut, instrument))
    if spec is None:
        return None
    inverted_anchors = tuple((y, x) for x, y in spec.strength_anchors)
    return round(piecewise_interpolate(inverted_anchors, target_stiffness), 3)
