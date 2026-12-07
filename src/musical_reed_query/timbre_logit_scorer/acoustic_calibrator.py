"""Stabilized logsumexp/softmax, temperature scaling ECE, and OOD energy gate."""

from __future__ import annotations

from decimal import Decimal, localcontext
import math
from typing import Sequence

from .contracts import CalibrationSummary

TIMBRE_ARCHETYPES: dict[str, tuple[float, ...]] = {
    "dark_warm": (0.36, 0.88, 0.72, 0.78, 0.86, 0.85),
    "symphonic_centered": (0.45, 0.80, 0.74, 0.78, 0.82, 0.84),
    "bright_projecting": (0.82, 0.48, 0.46, 0.90, 0.72, 0.68),
    "balanced_orchestral": (0.50, 0.74, 0.66, 0.80, 0.78, 0.78),
}


def stabilized_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) without overflow/underflow for extreme logits."""
    if not logits:
        raise ValueError("logits must be non-empty")
    for val in logits:
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"Non-finite logit encountered: {val}")
    m = max(logits)
    acc = sum(math.exp(x - m) for x in logits)
    return m + math.log(acc)


def stabilized_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute temperature-scaled softmax stably across extreme logit ranges."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [x / temperature for x in logits]
    lse = stabilized_logsumexp(scaled)
    probs = [math.exp(z - lse) for z in scaled]
    total = sum(probs)
    if total <= 0.0:
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [p / total for p in probs]


def decimal_logsumexp_oracle(logits: Sequence[float], precision: int = 50) -> float:
    """High-precision Decimal reference oracle for logsumexp parity verification."""
    if not logits:
        raise ValueError("logits must be non-empty")
    with localcontext() as ctx:
        ctx.prec = precision
        d_logits = [Decimal(str(x)) for x in logits]
        m = max(d_logits)
        acc = sum((x - m).exp() for x in d_logits)
        return float(m + acc.ln())


def compute_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(x; T) = -T * logsumexp(z / T)."""
    if not logits:
        return 0.0
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [x / temperature for x in logits]
    return -temperature * stabilized_logsumexp(scaled)


def compute_ece(
    probs_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    *,
    num_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error across uniform confidence bins."""
    if not probs_batch or len(probs_batch) != len(labels):
        raise ValueError("probs_batch and labels must be non-empty and equal length")
    n = len(labels)
    bins_conf: list[list[float]] = [[] for _ in range(num_bins)]
    bins_acc: list[list[float]] = [[] for _ in range(num_bins)]

    for probs, label in zip(probs_batch, labels):
        best_idx = max(range(len(probs)), key=lambda i: probs[i])
        conf = max(0.0, min(1.0, probs[best_idx]))
        acc = 1.0 if best_idx == label else 0.0
        b = min(num_bins - 1, int(conf * num_bins))
        bins_conf[b].append(conf)
        bins_acc[b].append(acc)

    ece = 0.0
    for confs, accs in zip(bins_conf, bins_acc):
        if not confs:
            continue
        avg_conf = sum(confs) / len(confs)
        avg_acc = sum(accs) / len(accs)
        ece += (len(confs) / n) * abs(avg_acc - avg_conf)
    return ece


def compute_nll(
    logits_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    temperature: float,
) -> float:
    """Compute mean negative log-likelihood for a candidate temperature."""
    total = 0.0
    for logits, label in zip(logits_batch, labels):
        scaled = [x / temperature for x in logits]
        lse = stabilized_logsumexp(scaled)
        total += lse - scaled[label]
    return total / len(labels)


def fit_temperature_scaling(
    logits_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    *,
    t_min: float = 0.2,
    t_max: float = 6.0,
) -> CalibrationSummary:
    """Fit optimal scalar temperature T minimizing validation NLL via golden-section search."""
    if not logits_batch or len(logits_batch) != len(labels):
        raise ValueError("logits_batch and labels must be non-empty and equal length")

    raw_probs = [stabilized_softmax(z, temperature=1.0) for z in logits_batch]
    raw_ece = compute_ece(raw_probs, labels)
    raw_nll = compute_nll(logits_batch, labels, 1.0)

    # Coarse grid first to avoid local flat spots, then golden-section refinement
    best_t = 1.0
    best_loss = raw_nll
    grid_steps = 40
    for i in range(grid_steps + 1):
        cand_t = t_min + (t_max - t_min) * (i / grid_steps)
        loss = compute_nll(logits_batch, labels, cand_t)
        if loss < best_loss:
            best_loss = loss
            best_t = cand_t

    lo = max(t_min, best_t - 0.35)
    hi = min(t_max, best_t + 0.35)
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    c = hi - phi * (hi - lo)
    d = lo + phi * (hi - lo)
    fc = compute_nll(logits_batch, labels, c)
    fd = compute_nll(logits_batch, labels, d)

    for _ in range(32):
        if fc < fd:
            hi = d
            d = c
            fd = fc
            c = hi - phi * (hi - lo)
            fc = compute_nll(logits_batch, labels, c)
        else:
            lo = c
            c = d
            fc = fd
            d = lo + phi * (hi - lo)
            fd = compute_nll(logits_batch, labels, d)

    fitted_t = 0.5 * (lo + hi)
    cal_probs = [stabilized_softmax(z, temperature=fitted_t) for z in logits_batch]
    cal_ece = compute_ece(cal_probs, labels)
    cal_nll = compute_nll(logits_batch, labels, fitted_t)

    return CalibrationSummary(
        fitted_temperature=fitted_t,
        raw_ece=raw_ece,
        calibrated_ece=cal_ece,
        raw_nll=raw_nll,
        calibrated_nll=cal_nll,
    )


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute bounded cosine similarity between two equal-length acoustic vectors."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))
