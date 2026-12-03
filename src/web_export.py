"""Export analysis results and sanitized settings to JSON for GitHub Pages UI."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.analyzer import AnalysisReport, SourceOption, TargetShipStatus, WarbondDeal
from src.rsi_client import StoreSnapshot


def sanitize_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of config with all webhook URLs and bot tokens stripped."""
    notify = config.get("notifications") or {}
    discord = notify.get("discord") or {}
    telegram = notify.get("telegram") or {}

    return {
        "account": dict(config.get("account") or {}),
        "target_ship": dict(config.get("target_ship") or {}),
        "filters": dict(config.get("filters") or {}),
        "notifications": {
            "notify_on_ended": bool(notify.get("notify_on_ended", False)),
            "discord": {"enabled": bool(discord.get("enabled", False))},
            "telegram": {"enabled": bool(telegram.get("enabled", False))},
        },
        "always_available_ships": list(config.get("always_available_ships") or []),
    }


def _serialize_source(src: SourceOption) -> dict[str, Any]:
    return {
        "ship_id": src.ship_id,
        "name": src.name,
        "msrp_cents": src.msrp_cents,
        "msrp_usd": src.msrp_usd,
        "cash_cost_cents": src.cash_cost_cents,
        "cash_cost_usd": src.cash_cost_usd,
        "is_always_available": src.is_always_available,
        "is_currently_in_store": src.is_currently_in_store,
    }


def _serialize_deal(deal: WarbondDeal) -> dict[str, Any]:
    src = deal.primary_source
    roi_pct = (
        round((deal.discount_cents / src.cash_cost_cents) * 100, 1)
        if src and src.cash_cost_cents > 0
        else None
    )
    return {
        "deal_key": deal.deal_key,
        "target_ship_id": deal.target_ship_id,
        "target_name": deal.target_name,
        "target_msrp_cents": deal.target_msrp_cents,
        "target_msrp_usd": deal.target_msrp_usd,
        "sku_id": deal.sku_id,
        "sku_title": deal.sku_title,
        "warbond_price_cents": deal.warbond_price_cents,
        "warbond_price_usd": deal.warbond_price_usd,
        "discount_cents": deal.discount_cents,
        "discount_usd": deal.discount_usd,
        "unlimited_stock": deal.unlimited_stock,
        "matches_filter": deal.matches_filter,
        "filter_reasons": list(deal.filter_reasons),
        "roi_pct": roi_pct,
        "best_always_available_sources": [
            _serialize_source(s) for s in deal.best_always_available_sources
        ],
        "best_any_sources": [_serialize_source(s) for s in deal.best_any_sources],
    }


def _serialize_target(ts: TargetShipStatus | None) -> dict[str, Any] | None:
    if ts is None:
        return None
    return {
        "name": ts.name,
        "expected_msrp_usd": ts.expected_msrp_cents / 100.0,
        "found_in_store": ts.found_in_store,
        "ship_id": ts.ship_id,
        "current_msrp_cents": ts.current_msrp_cents,
        "current_msrp_usd": (
            ts.current_msrp_cents / 100.0 if ts.current_msrp_cents is not None else None
        ),
        "available": ts.available,
        "has_warbond": ts.has_warbond,
        "warbond_price_usd": (
            ts.warbond_price_cents / 100.0 if ts.warbond_price_cents is not None else None
        ),
        "deadline_date": ts.deadline_date.isoformat() if ts.deadline_date else None,
        "days_until_deadline": ts.days_until_deadline,
        "target_kit_secured": ts.target_kit_secured,
        "recommended_final_from_ships": [
            _serialize_source(s) for s in ts.recommended_final_from_ships
        ],
    }


def build_web_payload(
    snapshot: StoreSnapshot,
    report: AnalysisReport,
    config: dict[str, Any],
    recent_events: list[dict[str, Any]] | None = None,
    generated_at_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build a self-contained JSON payload for the static GitHub Pages UI."""
    generated_at_utc = generated_at_utc or datetime.now(timezone.utc)
    available_to_ids = sorted(
        ship.id for ship in snapshot.to_ships if any(sku.available for sku in ship.skus)
    )

    return {
        "schema_version": 1,
        "generated_at_utc": generated_at_utc.isoformat(),
        "stats": {
            "total_from_ships": len(snapshot.from_ships),
            "total_to_ships": len(snapshot.to_ships),
            "total_warbonds": len(report.all_warbonds),
            "matching_warbonds": len(report.matching_warbonds),
        },
        "settings": sanitize_settings(config),
        "target_status": _serialize_target(report.target_status),
        "matching_warbonds": [_serialize_deal(d) for d in report.matching_warbonds],
        "all_warbonds": [_serialize_deal(d) for d in report.all_warbonds],
        "catalog": {
            "from_ships": [
                {"id": s.id, "name": s.name, "msrp_cents": s.msrp_cents}
                for s in sorted(snapshot.from_ships, key=lambda x: (x.msrp_cents, x.name.lower()))
            ],
            "available_to_ship_ids": available_to_ids,
        },
        "recent_events": list(recent_events or []),
    }


def write_web_payload(output_path: Path, payload: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, output_path)
