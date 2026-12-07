"""Tarjan SCC cycle detection and transition-masked beam search."""

from __future__ import annotations

from collections import deque

from .contracts import (
    CatalogSkuNode,
    CycleDiagnostic,
    RewriteCandidate,
    RewriteEdge,
)

DEFAULT_CUT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "filed": ("filed", "hybrid"),
    "unfiled": ("unfiled", "hybrid"),
    "hybrid": ("filed", "unfiled", "hybrid"),
}


def _extract_cycle_path(adj: dict[str, list[str]], scc: tuple[str, ...]) -> tuple[str, ...]:
    """Find a concrete minimal directed cycle inside a strongly connected component."""
    scc_set = set(scc)
    start = scc[0]
    if start in adj.get(start, ()):
        return (start, start)
    parent: dict[str, str | None] = {start: None}
    queue: deque[str] = deque([start])
    while queue:
        cur = queue.popleft()
        for nxt in sorted(adj.get(cur, ())):
            if nxt not in scc_set:
                continue
            if nxt == start:
                path = [start]
                node: str | None = cur
                while node is not None:
                    path.append(node)
                    node = parent[node]
                path.reverse()
                return tuple(path)
            if nxt not in parent:
                parent[nxt] = cur
                queue.append(nxt)
    return tuple(list(scc) + [start])


def detect_rewrite_cycles(edges: tuple[RewriteEdge, ...] | list[RewriteEdge]) -> CycleDiagnostic:
    """Run Tarjan's SCC algorithm to detect multi-node cycles and self-loops."""
    nodes: set[str] = set()
    adj: dict[str, list[str]] = {}
    self_loops: set[str] = set()

    for edge in edges:
        nodes.add(edge.src)
        nodes.add(edge.dst)
        adj.setdefault(edge.src, []).append(edge.dst)
        if edge.src == edge.dst:
            self_loops.add(edge.src)

    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    cyclic_sccs: list[tuple[str, ...]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for nxt in sorted(adj.get(node, ())):
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])

        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                component.append(w)
                if w == node:
                    break
            component.sort()
            if len(component) > 1 or (len(component) == 1 and component[0] in self_loops):
                cyclic_sccs.append(tuple(component))

    for vertex in sorted(nodes):
        if vertex not in indices:
            strongconnect(vertex)

    if not cyclic_sccs:
        return CycleDiagnostic(has_cycle=False, scc_groups=(), cycle_paths=(), error_code=None)

    cycle_paths = tuple(_extract_cycle_path(adj, scc) for scc in cyclic_sccs)
    return CycleDiagnostic(
        has_cycle=True,
        scc_groups=tuple(cyclic_sccs),
        cycle_paths=cycle_paths,
        error_code="ERR_SYNONYM_CYCLE",
    )


def wu_length_normalize(raw_log_score: float, path_len: int, alpha: float = 0.65) -> float:
    """Apply length penalty so short paths do not unfairly dominate multi-hop rewrites."""
    steps = max(1, path_len)
    penalty = ((5.0 + float(steps)) / 6.0) ** alpha
    # Note: raw_log_score is typically <= 0; dividing negative log-likelihood by >1 penalty
    # rewards valid multi-hop exploration relative to unnormalized sum while still preferring tight paths.
    return raw_log_score / penalty


def _has_repeated_ngram(path: tuple[str, ...], next_node: str, ngram_size: int) -> bool:
    """Block repeated n-grams and node revisits during beam expansion."""
    if next_node in path:
        return True
    if ngram_size <= 1 or len(path) + 1 < ngram_size:
        return False
    candidate = path + (next_node,)
    tail = candidate[-ngram_size:]
    for idx in range(len(candidate) - ngram_size):
        if candidate[idx : idx + ngram_size] == tail:
            return True
    return False


def is_valid_transition(
    prev_node: CatalogSkuNode,
    next_node: CatalogSkuNode,
    anchor_stiffness: float,
    *,
    max_step_delta: float = 0.45,
    max_total_drift: float = 0.38,
    allowed_cuts: dict[str, tuple[str, ...]] | None = None,
) -> tuple[bool, str | None]:
    """Enforce instrument parity, strength-band bounds, and cut-style transition mask."""
    if prev_node.instrument != next_node.instrument:
        return (False, "INSTRUMENT_MISMATCH")
    if abs(next_node.stiffness_index - prev_node.stiffness_index) > max_step_delta + 1e-9:
        return (False, "STEP_STIFFNESS_JUMP")
    if abs(next_node.stiffness_index - anchor_stiffness) > max_total_drift + 1e-9:
        return (False, "SOFT_HARD_BAND_MISMATCH")
    cut_map = allowed_cuts or DEFAULT_CUT_TRANSITIONS
    allowed_next = cut_map.get(prev_node.cut_style, (prev_node.cut_style,))
    if next_node.cut_style not in allowed_next:
        return (False, "CUT_STYLE_INCOMPATIBLE")
    return (True, None)


def beam_rewrite_search(
    start_sku: str,
    anchor_stiffness: float,
    nodes: dict[str, CatalogSkuNode],
    edges: tuple[RewriteEdge, ...],
    *,
    beam_width: int = 4,
    max_hops: int = 3,
    length_alpha: float = 0.65,
    ngram_size: int = 2,
    max_step_delta: float = 0.45,
    max_total_drift: float = 0.38,
    allowed_cuts: dict[str, tuple[str, ...]] | None = None,
) -> tuple[tuple[RewriteCandidate, ...], int]:
    """Run constrained beam search from start_sku without length bias or loops."""
    if start_sku not in nodes:
        return ((), 0)

    adj: dict[str, list[RewriteEdge]] = {}
    for edge in edges:
        adj.setdefault(edge.src, []).append(edge)
    for src in adj:
        adj[src].sort(key=lambda e: (-e.weight, e.dst))

    pruned_count = 0
    start_node = nodes[start_sku]
    # Beam item: (norm_score, raw_score, path, reasons)
    beam: list[tuple[float, float, tuple[str, ...], tuple[str, ...]]] = [
        (0.0, 0.0, (start_sku,), ("exact_seed",))
    ]
    completed: dict[str, RewriteCandidate] = {}

    for _hop in range(max_hops):
        next_beam: list[tuple[float, float, tuple[str, ...], tuple[str, ...]]] = []
        for _norm, raw_score, path, reasons in beam:
            cur_id = path[-1]
            cur_node = nodes[cur_id]
            for edge in adj.get(cur_id, ()):
                if edge.dst not in nodes:
                    continue
                if _has_repeated_ngram(path, edge.dst, ngram_size):
                    pruned_count += 1
                    continue
                dst_node = nodes[edge.dst]
                valid, _reason = is_valid_transition(
                    cur_node,
                    dst_node,
                    anchor_stiffness,
                    max_step_delta=max_step_delta,
                    max_total_drift=max_total_drift,
                    allowed_cuts=allowed_cuts,
                )
                if not valid:
                    pruned_count += 1
                    continue

                stiff_penalty = -0.35 * abs(dst_node.stiffness_index - anchor_stiffness)
                new_raw = raw_score + edge.weight + stiff_penalty
                new_path = path + (edge.dst,)
                new_reasons = reasons + (edge.reason,)
                norm_score = wu_length_normalize(new_raw, len(new_path) - 1, alpha=length_alpha)
                next_beam.append((norm_score, new_raw, new_path, new_reasons))

                cand = RewriteCandidate(
                    target_sku=edge.dst,
                    path=new_path,
                    raw_score=new_raw,
                    normalized_score=norm_score,
                    stiffness_delta=dst_node.stiffness_index - start_node.stiffness_index,
                    reasons=new_reasons,
                )
                prev_best = completed.get(edge.dst)
                if prev_best is None or cand.normalized_score > prev_best.normalized_score:
                    completed[edge.dst] = cand

        if not next_beam:
            break
        next_beam.sort(key=lambda item: (-item[0], item[2]))
        beam = next_beam[:beam_width]

    # Always include the direct seed SKU if stiffness is within drift band
    if abs(start_node.stiffness_index - anchor_stiffness) <= max_total_drift + 1e-9:
        seed_raw = -0.35 * abs(start_node.stiffness_index - anchor_stiffness)
        seed_cand = RewriteCandidate(
            target_sku=start_sku,
            path=(start_sku,),
            raw_score=seed_raw,
            normalized_score=seed_raw,
            stiffness_delta=0.0,
            reasons=("exact_seed",),
        )
        completed.setdefault(start_sku, seed_cand)

    ranked = sorted(
        completed.values(),
        key=lambda c: (-c.normalized_score, abs(c.stiffness_delta), c.target_sku),
    )
    return (tuple(ranked), pruned_count)
