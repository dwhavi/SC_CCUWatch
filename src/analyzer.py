"""Analyze RSI store snapshots for matching Warbond CCUs and target ship risks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from src.rsi_client import StoreSnapshot, ToShip


@dataclass(frozen=True)
class SourceOption:
    ship_id: int
    name: str
    msrp_cents: int
    cash_cost_cents: int
    is_always_available: bool
    is_currently_in_store: bool

    @property
    def msrp_usd(self) -> float:
        return self.msrp_cents / 100.0

    @property
    def cash_cost_usd(self) -> float:
        return self.cash_cost_cents / 100.0


@dataclass(frozen=True)
class WarbondDeal:
    target_ship_id: int
    target_name: str
    target_msrp_cents: int
    sku_id: int
    sku_title: str
    warbond_price_cents: int
    discount_cents: int
    unlimited_stock: bool
    best_always_available_sources: tuple[SourceOption, ...]
    best_any_sources: tuple[SourceOption, ...]
    matches_filter: bool
    filter_reasons: tuple[str, ...]

    @property
    def deal_key(self) -> str:
        return f"{self.target_ship_id}:{self.sku_id}"

    @property
    def target_msrp_usd(self) -> float:
        return self.target_msrp_cents / 100.0

    @property
    def warbond_price_usd(self) -> float:
        return self.warbond_price_cents / 100.0

    @property
    def discount_usd(self) -> float:
        return self.discount_cents / 100.0

    @property
    def primary_source(self) -> SourceOption | None:
        if self.best_always_available_sources:
            return self.best_always_available_sources[0]
        if self.best_any_sources:
            return self.best_any_sources[0]
        return None


@dataclass(frozen=True)
class TargetShipStatus:
    name: str
    expected_msrp_cents: int
    found_in_store: bool
    ship_id: int | None
    current_msrp_cents: int | None
    available: bool
    has_warbond: bool
    warbond_price_cents: int | None
    deadline_date: date | None
    days_until_deadline: int | None
    target_kit_secured: bool
    recommended_final_from_ships: tuple[SourceOption, ...]


@dataclass(frozen=True)
class AnalysisReport:
    all_warbonds: tuple[WarbondDeal, ...]
    matching_warbonds: tuple[WarbondDeal, ...]
    target_status: TargetShipStatus | None


def _norm(name: str) -> str:
    return " ".join(name.strip().lower().split())


def _find_best_sources(
    snapshot: StoreSnapshot,
    warbond_price_cents: int,
    min_from_msrp_cents: int,
    always_available_names: set[str],
    to_ship_available_ids: set[int],
    only_always_available: bool,
) -> tuple[SourceOption, ...]:
    """Find highest-MSRP source ship(s) strictly below warbond_price_cents."""
    candidates: list[SourceOption] = []
    for ship in snapshot.from_ships:
        if ship.msrp_cents >= warbond_price_cents:
            continue
        if ship.msrp_cents < min_from_msrp_cents:
            continue
        is_always = _norm(ship.name) in always_available_names
        if only_always_available and not is_always:
            continue
        candidates.append(
            SourceOption(
                ship_id=ship.id,
                name=ship.name,
                msrp_cents=ship.msrp_cents,
                cash_cost_cents=warbond_price_cents - ship.msrp_cents,
                is_always_available=is_always,
                is_currently_in_store=ship.id in to_ship_available_ids,
            )
        )

    if not candidates:
        return ()

    max_msrp = max(c.msrp_cents for c in candidates)
    best = [c for c in candidates if c.msrp_cents == max_msrp]
    best.sort(key=lambda c: (not c.is_currently_in_store, c.name.lower()))
    return tuple(best)


def _find_ship_by_name(ships: tuple[ToShip, ...], name: str) -> ToShip | None:
    target = _norm(name)
    for ship in ships:
        if _norm(ship.name) == target:
            return ship
    return None


def analyze_snapshot(
    snapshot: StoreSnapshot,
    config: dict[str, Any],
    today: date | None = None,
) -> AnalysisReport:
    """Detect all Warbond CCUs, apply user filters, and inspect target ship."""
    today = today or date.today()

    filters = config.get("filters") or {}
    min_target_msrp_cents = int(round(float(filters.get("min_target_msrp_usd", 45)) * 100))
    min_target_exclusive = bool(filters.get("min_target_exclusive", True))
    max_target_msrp_cents = int(round(float(filters.get("max_target_msrp_usd", 200)) * 100))
    max_target_inclusive = bool(filters.get("max_target_inclusive", True))
    min_discount_cents = int(round(float(filters.get("min_discount_usd", 5)) * 100))
    require_always_avail = bool(filters.get("require_always_available_from", True))
    max_cash_outlay_usd = filters.get("max_cash_outlay_usd")
    max_cash_outlay_cents = (
        int(round(float(max_cash_outlay_usd) * 100))
        if max_cash_outlay_usd is not None
        else None
    )

    account = config.get("account") or {}
    base_msrp_cents = int(round(float(account.get("base_ship_msrp_usd", 45)) * 100))
    owned_target_names = {
        _norm(ccu["to"])
        for ccu in (account.get("owned_ccus") or [])
        if isinstance(ccu, dict) and ccu.get("to")
    }
    skip_owned_targets = bool(filters.get("skip_owned_targets", True))

    always_available_names = {
        _norm(name) for name in (config.get("always_available_ships") or [])
    }

    to_ship_available_ids = {
        ship.id
        for ship in snapshot.to_ships
        if any(sku.available for sku in ship.skus)
    }

    all_deals: list[WarbondDeal] = []
    for ship in snapshot.to_ships:
        for sku in ship.skus:
            if not sku.available:
                continue
            discount_cents = ship.msrp_cents - sku.price_cents
            if discount_cents <= 0 and not sku.is_warbond_title:
                continue
            if discount_cents <= 0:
                continue

            best_always = _find_best_sources(
                snapshot=snapshot,
                warbond_price_cents=sku.price_cents,
                min_from_msrp_cents=base_msrp_cents,
                always_available_names=always_available_names,
                to_ship_available_ids=to_ship_available_ids,
                only_always_available=True,
            )
            best_any = _find_best_sources(
                snapshot=snapshot,
                warbond_price_cents=sku.price_cents,
                min_from_msrp_cents=base_msrp_cents,
                always_available_names=always_available_names,
                to_ship_available_ids=to_ship_available_ids,
                only_always_available=False,
            )

            reasons: list[str] = []
            if min_target_exclusive:
                if not (ship.msrp_cents > min_target_msrp_cents):
                    reasons.append(f"정가 ${ship.msrp_usd:.0f} <= 최소 ${min_target_msrp_cents/100:.0f}")
            else:
                if not (ship.msrp_cents >= min_target_msrp_cents):
                    reasons.append(f"정가 ${ship.msrp_usd:.0f} < 최소 ${min_target_msrp_cents/100:.0f}")

            if max_target_inclusive:
                if not (ship.msrp_cents <= max_target_msrp_cents):
                    reasons.append(f"정가 ${ship.msrp_usd:.0f} > 최대 ${max_target_msrp_cents/100:.0f}")
            else:
                if not (ship.msrp_cents < max_target_msrp_cents):
                    reasons.append(f"정가 ${ship.msrp_usd:.0f} >= 최대 ${max_target_msrp_cents/100:.0f}")

            if discount_cents < min_discount_cents:
                reasons.append(f"할인 ${discount_cents/100:.0f} < 최소 ${min_discount_cents/100:.0f}")

            if skip_owned_targets and _norm(ship.name) in owned_target_names:
                reasons.append("이미 보유 중인 목표 CCU")

            if require_always_avail:
                if not best_always:
                    reasons.append("상시 판매 출발 함선 없음")
                elif max_cash_outlay_cents is not None and best_always[0].cash_cost_cents > max_cash_outlay_cents:
                    reasons.append(
                        f"최소 실결제 ${best_always[0].cash_cost_usd:.0f} > 상한 ${max_cash_outlay_cents/100:.0f}"
                    )
            elif max_cash_outlay_cents is not None and best_any:
                if best_any[0].cash_cost_cents > max_cash_outlay_cents:
                    reasons.append(
                        f"최소 실결제 ${best_any[0].cash_cost_usd:.0f} > 상한 ${max_cash_outlay_cents/100:.0f}"
                    )

            all_deals.append(
                WarbondDeal(
                    target_ship_id=ship.id,
                    target_name=ship.name,
                    target_msrp_cents=ship.msrp_cents,
                    sku_id=sku.id,
                    sku_title=sku.title,
                    warbond_price_cents=sku.price_cents,
                    discount_cents=discount_cents,
                    unlimited_stock=sku.unlimited_stock,
                    best_always_available_sources=best_always,
                    best_any_sources=best_any,
                    matches_filter=len(reasons) == 0,
                    filter_reasons=tuple(reasons),
                )
            )

    all_deals.sort(key=lambda d: (d.target_msrp_cents, -d.discount_cents, d.target_name.lower()))
    matching = tuple(d for d in all_deals if d.matches_filter)

    target_status = _inspect_target_ship(
        snapshot=snapshot,
        config=config,
        always_available_names=always_available_names,
        to_ship_available_ids=to_ship_available_ids,
        today=today,
    )

    return AnalysisReport(
        all_warbonds=tuple(all_deals),
        matching_warbonds=matching,
        target_status=target_status,
    )


def _inspect_target_ship(
    snapshot: StoreSnapshot,
    config: dict[str, Any],
    always_available_names: set[str],
    to_ship_available_ids: set[int],
    today: date,
) -> TargetShipStatus | None:
    target_cfg = config.get("target_ship") or {}
    target_name = str(target_cfg.get("name") or "").strip()
    if not target_name:
        return None

    expected_msrp_cents = int(round(float(target_cfg.get("expected_msrp_usd", 200)) * 100))
    target_kit_secured = bool(target_cfg.get("final_kit_secured", False))

    deadline_raw = target_cfg.get("deadline_date")
    deadline_dt: date | None = None
    days_left: int | None = None
    if deadline_raw:
        deadline_dt = date.fromisoformat(str(deadline_raw))
        days_left = (deadline_dt - today).days

    ship = _find_ship_by_name(snapshot.to_ships, target_name)
    if ship is None:
        return TargetShipStatus(
            name=target_name,
            expected_msrp_cents=expected_msrp_cents,
            found_in_store=False,
            ship_id=None,
            current_msrp_cents=None,
            available=False,
            has_warbond=False,
            warbond_price_cents=None,
            deadline_date=deadline_dt,
            days_until_deadline=days_left,
            target_kit_secured=target_kit_secured,
            recommended_final_from_ships=(),
        )

    avail_skus = [s for s in ship.skus if s.available]
    wb_skus = [s for s in avail_skus if s.price_cents < ship.msrp_cents]
    min_wb = min((s.price_cents for s in wb_skus), default=None)

    base_price_for_final = min_wb if min_wb is not None else ship.msrp_cents
    final_sources = _find_best_sources(
        snapshot=snapshot,
        warbond_price_cents=base_price_for_final,
        min_from_msrp_cents=0,
        always_available_names=always_available_names,
        to_ship_available_ids=to_ship_available_ids,
        only_always_available=True,
    )

    return TargetShipStatus(
        name=ship.name,
        expected_msrp_cents=expected_msrp_cents,
        found_in_store=True,
        ship_id=ship.id,
        current_msrp_cents=ship.msrp_cents,
        available=len(avail_skus) > 0,
        has_warbond=len(wb_skus) > 0,
        warbond_price_cents=min_wb,
        deadline_date=deadline_dt,
        days_until_deadline=days_left,
        target_kit_secured=target_kit_secured,
        recommended_final_from_ships=final_sources,
    )
