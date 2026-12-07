"""UTC half-open interval normalization and overlap detection for lot recall rules."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .contracts import (
    DiscontinuedLotRule,
    LotDisposition,
    LotOverlapConflict,
)


def parse_utc_timestamp(value: str | datetime) -> datetime:
    """Normalize ISO-8601 strings or datetimes into timezone-aware UTC timestamps."""
    if isinstance(value, datetime):
        dt = value
    else:
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_lot_rules_from_records(records: list[dict[str, Any]]) -> tuple[DiscontinuedLotRule, ...]:
    """Parse raw dictionary lot entries into validated half-open UTC rules."""
    rules: list[DiscontinuedLotRule] = []
    for item in records:
        v_from = parse_utc_timestamp(item["valid_from"])
        v_until = parse_utc_timestamp(item["valid_until"])
        if v_from >= v_until:
            raise ValueError(
                f"Invalid half-open interval for {item['lot_code']}: valid_from ({v_from}) >= valid_until ({v_until})"
            )
        rules.append(
            DiscontinuedLotRule(
                lot_code=str(item["lot_code"]).upper(),
                brand=str(item["brand"]),
                cut=str(item["cut"]),
                instrument=str(item["instrument"]),
                sku_id=str(item["sku_id"]),
                disposition=LotDisposition(item["disposition"]),
                reason=str(item["reason"]),
                replacement_sku=str(item.get("replacement_sku", "")),
                replacement_lot=str(item.get("replacement_lot", "")),
                valid_from=v_from,
                valid_until=v_until,
                priority=int(item.get("priority", 50)),
            )
        )
    return tuple(rules)


def detect_window_overlaps(
    rules: tuple[DiscontinuedLotRule, ...] | list[DiscontinuedLotRule],
) -> tuple[LotOverlapConflict, ...]:
    """Detect overlapping half-open [valid_from, valid_until) windows for identical lot+SKU."""
    by_key: dict[tuple[str, str], list[DiscontinuedLotRule]] = {}
    for rule in rules:
        by_key.setdefault((rule.lot_code, rule.sku_id), []).append(rule)

    conflicts: list[LotOverlapConflict] = []
    for (lot_code, sku_id), group in sorted(by_key.items()):
        ordered = sorted(group, key=lambda r: (r.valid_from, r.valid_until, -r.priority))
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                a = ordered[i]
                b = ordered[j]
                if b.valid_from >= a.valid_until:
                    break
                overlap_start = max(a.valid_from, b.valid_from)
                overlap_end = min(a.valid_until, b.valid_until)
                if overlap_start < overlap_end:
                    conflicts.append(
                        LotOverlapConflict(
                            lot_code=lot_code,
                            sku_id=sku_id,
                            overlap_start=overlap_start,
                            overlap_end=overlap_end,
                            rule_a_priority=a.priority,
                            rule_b_priority=b.priority,
                        )
                    )
    return tuple(conflicts)


def is_in_half_open_window(eval_utc: datetime, valid_from: datetime, valid_until: datetime) -> bool:
    """Evaluate strict half-open membership: valid_from <= eval_utc < valid_until."""
    return valid_from <= eval_utc < valid_until


def select_active_lot_rules(
    rules: tuple[DiscontinuedLotRule, ...],
    *,
    lot_code: str,
    sku_id: str | None,
    eval_utc: datetime,
) -> tuple[list[DiscontinuedLotRule], bool]:
    """Return active matching rules ordered deterministically by priority and recency."""
    norm_lot = lot_code.strip().upper()
    hits: list[DiscontinuedLotRule] = []
    for rule in rules:
        if rule.lot_code != norm_lot:
            continue
        if sku_id and rule.sku_id != sku_id:
            continue
        if is_in_half_open_window(eval_utc, rule.valid_from, rule.valid_until):
            hits.append(rule)
    hits.sort(key=lambda r: (-r.priority, -r.valid_from.timestamp(), r.sku_id))
    return (hits, len(hits) > 1)
