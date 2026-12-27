"""Client for querying the public RSI Pledge Store Ship Upgrade GraphQL API."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

RSI_UPGRADE_GRAPHQL_URL = (
    "https://robertsspaceindustries.com/pledge-store/api/upgrade/graphql"
)

FILTER_SHIPS_QUERY = """
query filterShips($fromId: Int, $fromFilters: [FilterConstraintValues], $toFilters: [FilterConstraintValues]) {
  from(to: $fromId, filters: $fromFilters) {
    ships {
      id
      name
      msrp
    }
  }
  to(from: $fromId, filters: $toFilters) {
    ships {
      id
      name
      msrp
      skus {
        id
        title
        price
        upgradePrice
        unlimitedStock
        available
      }
    }
  }
}
""".strip()


@dataclass(frozen=True)
class ShipSku:
    id: int
    title: str
    price_cents: int
    upgrade_price_cents: int | None
    unlimited_stock: bool
    available: bool

    @property
    def price_usd(self) -> float:
        return self.price_cents / 100.0

    @property
    def is_warbond_title(self) -> bool:
        return "warbond" in self.title.lower()


@dataclass(frozen=True)
class FromShip:
    id: int
    name: str
    msrp_cents: int

    @property
    def msrp_usd(self) -> float:
        return self.msrp_cents / 100.0


@dataclass(frozen=True)
class ToShip:
    id: int
    name: str
    msrp_cents: int
    skus: tuple[ShipSku, ...]

    @property
    def msrp_usd(self) -> float:
        return self.msrp_cents / 100.0


@dataclass(frozen=True)
class StoreSnapshot:
    from_ships: tuple[FromShip, ...]
    to_ships: tuple[ToShip, ...]


class RsiApiError(RuntimeError):
    """Raised when the RSI API request fails or returns invalid data."""


def parse_snapshot(payload: dict[str, Any]) -> StoreSnapshot:
    """Parse raw GraphQL JSON response into a typed StoreSnapshot."""
    if "errors" in payload and payload["errors"]:
        raise RsiApiError(f"RSI GraphQL returned errors: {payload['errors']}")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise RsiApiError("RSI GraphQL response missing 'data' object.")

    raw_from = (data.get("from") or {}).get("ships") or []
    raw_to = (data.get("to") or {}).get("ships") or []

    from_ships = tuple(
        FromShip(
            id=int(item["id"]),
            name=str(item["name"]).strip(),
            msrp_cents=int(item["msrp"]),
        )
        for item in raw_from
        if item.get("msrp") is not None
    )

    to_ships: list[ToShip] = []
    for item in raw_to:
        if item.get("msrp") is None:
            continue
        skus = tuple(
            ShipSku(
                id=int(sku["id"]),
                title=str(sku.get("title") or "").strip(),
                price_cents=int(sku["price"]),
                upgrade_price_cents=(
                    int(sku["upgradePrice"])
                    if sku.get("upgradePrice") is not None
                    else None
                ),
                unlimited_stock=bool(sku.get("unlimitedStock", False)),
                available=bool(sku.get("available", False)),
            )
            for sku in (item.get("skus") or [])
            if sku.get("price") is not None
        )
        to_ships.append(
            ToShip(
                id=int(item["id"]),
                name=str(item["name"]).strip(),
                msrp_cents=int(item["msrp"]),
                skus=skus,
            )
        )

    return StoreSnapshot(from_ships=from_ships, to_ships=tuple(to_ships))


def _describe_error(exc: Exception) -> str:
    """Human-readable error description including the HTTP status when present."""
    if isinstance(exc, urllib.error.HTTPError):
        detail = f"HTTP {exc.code} {exc.reason}"
        try:
            body = exc.read(500).decode("utf-8", errors="replace").strip()
        except Exception:
            body = ""
        if body:
            detail += f" | body: {body[:300]}"
        return detail
    return f"{type(exc).__name__}: {exc}"


def _retry_after_sec(exc: Exception) -> float | None:
    """Server-provided Retry-After delay (seconds), capped, when present."""
    if isinstance(exc, urllib.error.HTTPError) and exc.headers is not None:
        raw = exc.headers.get("Retry-After")
        if raw:
            try:
                return min(max(float(raw), 0.0), 120.0)
            except ValueError:
                return None
    return None


def fetch_store_snapshot(
    url: str = RSI_UPGRADE_GRAPHQL_URL,
    timeout_sec: int = 20,
    retries: int = 5,
    retry_delay_sec: float = 5.0,
) -> StoreSnapshot:
    """Fetch current upgradeable ships and SKUs from RSI Pledge Store."""
    body = json.dumps(
        {
            "operationName": "filterShips",
            "variables": {"fromFilters": [], "toFilters": []},
            "query": FILTER_SHIPS_QUERY,
        }
    ).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Origin": "https://robertsspaceindustries.com",
        "Referer": "https://robertsspaceindustries.com/pledge",
    }

    attempts = max(1, retries)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw = resp.read().decode("utf-8")
            payload = json.loads(raw)
            return parse_snapshot(payload)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RsiApiError) as exc:
            last_error = exc
            # Log every failed attempt with its HTTP status so the next
            # failure is diagnosable from the workflow log alone.
            print(
                f"[WARN] RSI API attempt {attempt}/{attempts} failed: {_describe_error(exc)}",
                file=sys.stderr,
            )
            if attempt < attempts:
                # Exponential backoff: 5s, 10s, 20s, 40s with the defaults.
                # A server Retry-After hint (e.g. on 429) takes precedence
                # when it asks for a longer wait.
                delay = retry_delay_sec * (2 ** (attempt - 1))
                retry_after = _retry_after_sec(exc)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                time.sleep(delay)

    raise RsiApiError(
        f"Failed to fetch RSI store snapshot after {attempts} attempts: "
        f"{_describe_error(last_error) if last_error else 'unknown error'}"
    )
