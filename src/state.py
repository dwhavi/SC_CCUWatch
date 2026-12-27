"""State persistence and event diffing to prevent duplicate alerts."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.analyzer import AnalysisReport, TargetShipStatus, WarbondDeal


@dataclass(frozen=True)
class AlertEvent:
    kind: str  # NEW_WARBOND, UPDATED_WARBOND, ENDED_WARBOND, TARGET_UNAVAILABLE, TARGET_AVAILABLE, TARGET_PRICE_CHANGED, TARGET_DEADLINE
    severity: str  # info, deal, warning, critical
    title: str
    summary: str
    details: dict[str, Any]


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {
            "initialized": False,
            "last_checked_utc": None,
            "active_deals": {},
            "target_ship": None,
            "sent_deadline_milestones": [],
            "recent_events": [],
            "consecutive_fetch_failures": 0,
        }
    with state_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("initialized", True)
    data.setdefault("active_deals", {})
    data.setdefault("target_ship", None)
    data.setdefault("sent_deadline_milestones", [])
    data.setdefault("recent_events", [])
    data.setdefault("consecutive_fetch_failures", 0)
    return data


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, state_path)


def _serialize_deal(deal: WarbondDeal) -> dict[str, Any]:
    src = deal.primary_source
    return {
        "target_ship_id": deal.target_ship_id,
        "target_name": deal.target_name,
        "target_msrp_cents": deal.target_msrp_cents,
        "sku_id": deal.sku_id,
        "sku_title": deal.sku_title,
        "warbond_price_cents": deal.warbond_price_cents,
        "discount_cents": deal.discount_cents,
        "recommended_from": src.name if src else None,
        "recommended_from_msrp_cents": src.msrp_cents if src else None,
        "cash_cost_cents": src.cash_cost_cents if src else None,
    }


def _format_deal_details(deal: WarbondDeal) -> dict[str, Any]:
    always_names = [
        f"{s.name} (${s.msrp_usd:.0f})" for s in deal.best_always_available_sources
    ]
    src = deal.primary_source
    roi_pct = (
        round((deal.discount_cents / src.cash_cost_cents) * 100, 1)
        if src and src.cash_cost_cents > 0
        else None
    )
    return {
        "target_name": deal.target_name,
        "target_msrp_usd": deal.target_msrp_usd,
        "warbond_price_usd": deal.warbond_price_usd,
        "discount_usd": deal.discount_usd,
        "sku_title": deal.sku_title,
        "recommended_from": ", ".join(always_names) if always_names else (src.name if src else "없음"),
        "from_msrp_usd": src.msrp_usd if src else None,
        "cash_cost_usd": src.cash_cost_usd if src else None,
        "is_always_available_from": bool(deal.best_always_available_sources),
        "roi_pct": roi_pct,
        "upgrade_url": "https://robertsspaceindustries.com/pledge",
    }


def diff_and_build_next_state(
    report: AnalysisReport,
    prev_state: dict[str, Any],
    config: dict[str, Any],
    now_utc: datetime | None = None,
) -> tuple[list[AlertEvent], dict[str, Any]]:
    """Compare current report against previous state and emit alert events."""
    now_utc = now_utc or datetime.now(timezone.utc)
    notify_cfg = config.get("notifications") or {}
    notify_on_ended = bool(notify_cfg.get("notify_on_ended", False))

    prev_deals: dict[str, dict[str, Any]] = prev_state.get("active_deals") or {}
    next_deals: dict[str, dict[str, Any]] = {}
    events: list[AlertEvent] = []

    for deal in report.matching_warbonds:
        serialized = _serialize_deal(deal)
        next_deals[deal.deal_key] = serialized
        prev = prev_deals.get(deal.deal_key)
        details = _format_deal_details(deal)
        src = deal.primary_source

        if prev is None:
            route_str = (
                f"{src.name} (${src.msrp_usd:.0f}) -> {deal.target_name} "
                f"(${deal.warbond_price_usd:.0f} WB / 정가 ${deal.target_msrp_usd:.0f}, "
                f"실결제 ${src.cash_cost_usd:.0f}, 할인 ${deal.discount_usd:.0f})"
                if src
                else f"{deal.target_name} (${deal.warbond_price_usd:.0f} WB / 정가 ${deal.target_msrp_usd:.0f}, 할인 ${deal.discount_usd:.0f})"
            )
            events.append(
                AlertEvent(
                    kind="NEW_WARBOND",
                    severity="deal",
                    title=f"[신규 워본드 CCU] {deal.target_name} (-${deal.discount_usd:.0f})",
                    summary=route_str,
                    details=details,
                )
            )
        elif (
            prev.get("warbond_price_cents") != deal.warbond_price_cents
            or prev.get("target_msrp_cents") != deal.target_msrp_cents
        ):
            old_wb = prev.get("warbond_price_cents", 0) / 100.0
            old_disc = prev.get("discount_cents", 0) / 100.0
            events.append(
                AlertEvent(
                    kind="UPDATED_WARBOND",
                    severity="deal",
                    title=f"[워본드 CCU 가격 변경] {deal.target_name} (-${deal.discount_usd:.0f})",
                    summary=(
                        f"워본드가 ${old_wb:.0f} -> ${deal.warbond_price_usd:.0f} "
                        f"(할인 ${old_disc:.0f} -> ${deal.discount_usd:.0f})"
                    ),
                    details=details,
                )
            )

    if notify_on_ended:
        for key, prev in prev_deals.items():
            if key not in next_deals:
                events.append(
                    AlertEvent(
                        kind="ENDED_WARBOND",
                        severity="info",
                        title=f"[워본드 CCU 종료] {prev.get('target_name', key)}",
                        summary=(
                            f"{prev.get('target_name')} "
                            f"(${prev.get('warbond_price_cents', 0)/100:.0f} WB) 판매가 종료되었습니다."
                        ),
                        details={
                            "target_name": prev.get("target_name"),
                            "warbond_price_usd": prev.get("warbond_price_cents", 0) / 100.0,
                            "discount_usd": prev.get("discount_cents", 0) / 100.0,
                        },
                    )
                )

    sent_milestones = set(prev_state.get("sent_deadline_milestones") or [])
    next_target_state = _diff_target_ship(
        target=report.target_status,
        prev_target=prev_state.get("target_ship"),
        config=config,
        sent_milestones=sent_milestones,
        events=events,
    )

    prev_recent = list(prev_state.get("recent_events") or [])
    new_recent = [
        {
            "timestamp_utc": now_utc.isoformat(),
            "kind": ev.kind,
            "severity": ev.severity,
            "title": ev.title,
            "summary": ev.summary,
        }
        for ev in events
    ]
    combined_recent = (new_recent + prev_recent)[:30]

    next_state = {
        "initialized": True,
        "last_checked_utc": now_utc.isoformat(),
        "active_deals": next_deals,
        "target_ship": next_target_state,
        "sent_deadline_milestones": sorted(sent_milestones, reverse=True),
        "recent_events": combined_recent,
        # A successful fetch resets the consecutive-failure counter.
        "consecutive_fetch_failures": 0,
    }
    return events, next_state


def _diff_target_ship(
    target: TargetShipStatus | None,
    prev_target: dict[str, Any] | None,
    config: dict[str, Any],
    sent_milestones: set[int],
    events: list[AlertEvent],
) -> dict[str, Any] | None:
    if target is None:
        return None

    target_cfg = config.get("target_ship") or {}
    milestones = [int(d) for d in (target_cfg.get("deadline_alert_days") or [45, 30, 14, 7, 3, 1, 0])]

    final_from_desc = (
        ", ".join(f"{s.name} (${s.msrp_usd:.0f})" for s in target.recommended_final_from_ships)
        if target.recommended_final_from_ships
        else "확인 필요"
    )
    final_cost = (
        target.recommended_final_from_ships[0].cash_cost_usd
        if target.recommended_final_from_ships
        else None
    )

    if prev_target is not None:
        was_available = bool(prev_target.get("available", False))
        prev_msrp = prev_target.get("current_msrp_cents")

        if was_available and not target.available and not target.target_kit_secured:
            events.append(
                AlertEvent(
                    kind="TARGET_UNAVAILABLE",
                    severity="critical",
                    title=f"[긴급] 목표 함선 {target.name} 스토어 판매 중단 감지!",
                    summary=f"{target.name} 업그레이드 SKU가 RSI 스토어에서 사라졌거나 품절되었습니다.",
                    details={
                        "target_name": target.name,
                        "deadline_date": str(target.deadline_date) if target.deadline_date else None,
                    },
                )
            )
        elif not was_available and target.available:
            events.append(
                AlertEvent(
                    kind="TARGET_AVAILABLE",
                    severity="info",
                    title=f"[목표 함선 재입고] {target.name} 업그레이드 가능",
                    summary=f"{target.name} (정가 ${target.current_msrp_cents/100:.0f}) 업그레이드가 스토어에 표시되었습니다.",
                    details={
                        "target_name": target.name,
                        "current_msrp_usd": target.current_msrp_cents / 100.0 if target.current_msrp_cents else None,
                    },
                )
            )

        if (
            prev_msrp is not None
            and target.current_msrp_cents is not None
            and prev_msrp != target.current_msrp_cents
        ):
            events.append(
                AlertEvent(
                    kind="TARGET_PRICE_CHANGED",
                    severity="warning",
                    title=f"[목표 함선 가격 변동] {target.name}",
                    summary=f"정가 ${prev_msrp/100:.0f} -> ${target.current_msrp_cents/100:.0f}",
                    details={
                        "target_name": target.name,
                        "old_msrp_usd": prev_msrp / 100.0,
                        "new_msrp_usd": target.current_msrp_cents / 100.0,
                    },
                )
            )

    if (
        not target.target_kit_secured
        and target.days_until_deadline is not None
        and target.days_until_deadline >= 0
    ):
        due = [m for m in milestones if target.days_until_deadline <= m and m not in sent_milestones]
        if due:
            # Trigger the most urgent (smallest) un-sent milestone and mark coarser milestones as sent too
            triggered = min(due)
            for m in due:
                sent_milestones.add(m)
            cost_note = f" (실결제 ${final_cost:.0f})" if final_cost is not None else ""
            events.append(
                AlertEvent(
                    kind="TARGET_DEADLINE",
                    severity="warning" if triggered > 7 else "critical",
                    title=f"[단종 임박 D-{target.days_until_deadline}] {target.name} 최종 킷 확보 필요",
                    summary=(
                        f"{target.name} 단종 예정일({target.deadline_date})까지 {target.days_until_deadline}일 남았습니다. "
                        f"추천 최종 킷 출발 함선: {final_from_desc}{cost_note}"
                    ),
                    details={
                        "target_name": target.name,
                        "deadline_date": str(target.deadline_date),
                        "days_until_deadline": target.days_until_deadline,
                        "recommended_final_from": final_from_desc,
                        "final_cash_cost_usd": final_cost,
                    },
                )
            )

    return {
        "name": target.name,
        "found_in_store": target.found_in_store,
        "available": target.available,
        "current_msrp_cents": target.current_msrp_cents,
        "has_warbond": target.has_warbond,
        "warbond_price_cents": target.warbond_price_cents,
    }
