"""Unit tests for SC_CCUWatch."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import ccu_watch
from src.analyzer import analyze_snapshot
from src.notifier import build_discord_payload, build_telegram_text
from src.rsi_client import RsiApiError, fetch_store_snapshot, parse_snapshot
from src.state import diff_and_build_next_state, load_state, save_state
from src.web_export import build_web_payload, sanitize_settings

SAMPLE_RSI_PAYLOAD = {
    "data": {
        "from": {
            "ships": [
                {"id": 326, "name": "Skylark", "msrp": 4500},
                {"id": 242, "name": "Cutter", "msrp": 4500},
                {"id": 10, "name": "350r", "msrp": 12500},
                {"id": 234, "name": "C1 Spirit", "msrp": 12500},
                {"id": 31, "name": "Freelancer DUR", "msrp": 13500},
                {"id": 165, "name": "Vulture", "msrp": 17500},
                {"id": 109, "name": "Prospector", "msrp": 17500},
                {"id": 46, "name": "Constellation Mk IV Taurus", "msrp": 20000},
            ]
        },
        "to": {
            "ships": [
                {
                    "id": 234,
                    "name": "C1 Spirit",
                    "msrp": 12500,
                    "skus": [
                        {
                            "id": 16431,
                            "title": "Standard Edition",
                            "price": 12500,
                            "upgradePrice": None,
                            "unlimitedStock": True,
                            "available": True,
                        }
                    ],
                },
                {
                    "id": 329,
                    "name": "Marauder",
                    "msrp": 15000,
                    "skus": [
                        {
                            "id": 19759,
                            "title": "Warbond Edition",
                            "price": 13500,
                            "upgradePrice": None,
                            "unlimitedStock": True,
                            "available": True,
                        },
                        {
                            "id": 19753,
                            "title": "Standard Edition",
                            "price": 15000,
                            "upgradePrice": None,
                            "unlimitedStock": True,
                            "available": True,
                        },
                    ],
                },
                {
                    "id": 330,
                    "name": "Hyun",
                    "msrp": 22000,
                    "skus": [
                        {
                            "id": 19910,
                            "title": "Warbond Edition",
                            "price": 20000,
                            "upgradePrice": None,
                            "unlimitedStock": True,
                            "available": True,
                        }
                    ],
                },
                {
                    "id": 46,
                    "name": "Constellation Mk IV Taurus",
                    "msrp": 20000,
                    "skus": [
                        {
                            "id": 16323,
                            "title": "Standard Edition",
                            "price": 20000,
                            "upgradePrice": None,
                            "unlimitedStock": True,
                            "available": True,
                        }
                    ],
                },
            ]
        },
    }
}


def make_config() -> dict:
    return {
        "account": {
            "base_ship_name": "Skylark",
            "base_ship_msrp_usd": 45,
            "owned_ccus": [],
        },
        "target_ship": {
            "name": "Constellation Mk IV Taurus",
            "expected_msrp_usd": 200,
            "deadline_date": "2027-01-27",
            "deadline_alert_days": [45, 30, 14, 7, 3, 1, 0],
            "final_kit_secured": False,
        },
        "filters": {
            "min_target_msrp_usd": 45,
            "min_target_exclusive": True,
            "max_target_msrp_usd": 200,
            "max_target_inclusive": True,
            "min_discount_usd": 5,
            "require_always_available_from": True,
            "max_cash_outlay_usd": None,
            "skip_owned_targets": True,
        },
        "notifications": {
            "notify_on_ended": True,
            "discord": {"enabled": False},
            "telegram": {"enabled": False},
        },
        "always_available_ships": [
            "Cutter",
            "C1 Spirit",
            "Freelancer DUR",
            "Vulture",
            "Prospector",
            "Constellation Mk IV Taurus",
        ],
    }


class TestCcuWatch(unittest.TestCase):
    def test_analyze_finds_warbond_and_picks_always_available_source(self) -> None:
        snapshot = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()
        report = analyze_snapshot(snapshot, cfg, today=date(2026, 12, 2))

        self.assertEqual(len(report.all_warbonds), 2)
        self.assertEqual(len(report.matching_warbonds), 1)

        deal = report.matching_warbonds[0]
        self.assertEqual(deal.target_name, "Marauder")
        self.assertEqual(deal.discount_cents, 1500)
        # Must pick C1 Spirit ($125, always available), NOT 350r ($125, limited) or Freelancer DUR ($135 == WB price)
        self.assertEqual(len(deal.best_always_available_sources), 1)
        self.assertEqual(deal.best_always_available_sources[0].name, "C1 Spirit")
        self.assertEqual(deal.best_always_available_sources[0].cash_cost_cents, 1000)

        # Target ship status check
        assert report.target_status is not None
        self.assertTrue(report.target_status.available)
        self.assertEqual(report.target_status.days_until_deadline, 56)
        self.assertEqual(
            {s.name for s in report.target_status.recommended_final_from_ships},
            {"Vulture", "Prospector"},
        )

    def test_skip_owned_target_ccu(self) -> None:
        snapshot = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()
        cfg["account"]["owned_ccus"] = [{"from": "C1 Spirit", "to": "Marauder", "paid_usd": 10}]
        report = analyze_snapshot(snapshot, cfg, today=date(2026, 12, 2))
        self.assertEqual(len(report.matching_warbonds), 0)

    def test_state_diff_deduplication_and_deadline_alerts(self) -> None:
        snapshot = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()

        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            state0 = load_state(state_path)

            # First run: emits NEW_WARBOND for Marauder, no deadline alert yet (56 days > 45)
            report1 = analyze_snapshot(snapshot, cfg, today=date(2026, 12, 2))
            events1, state1 = diff_and_build_next_state(
                report1, state0, cfg, now_utc=datetime(2026, 12, 2, tzinfo=timezone.utc)
            )
            self.assertEqual([e.kind for e in events1], ["NEW_WARBOND"])
            save_state(state_path, state1)

            # Second identical run: emits nothing
            reloaded = load_state(state_path)
            events2, state2 = diff_and_build_next_state(
                report1, reloaded, cfg, now_utc=datetime(2026, 12, 2, 1, tzinfo=timezone.utc)
            )
            self.assertEqual(events2, [])

            # Run at D-14: emits TARGET_DEADLINE once
            report_d14 = analyze_snapshot(snapshot, cfg, today=date(2027, 1, 13))
            events3, state3 = diff_and_build_next_state(
                report_d14, state2, cfg, now_utc=datetime(2027, 1, 13, tzinfo=timezone.utc)
            )
            self.assertEqual([e.kind for e in events3], ["TARGET_DEADLINE"])
            self.assertIn("D-14", events3[0].title)

            # Re-run on same day D-14: deduplicated
            events4, _ = diff_and_build_next_state(
                report_d14, state3, cfg, now_utc=datetime(2027, 1, 13, 1, tzinfo=timezone.utc)
            )
            self.assertEqual(events4, [])

    def test_target_unavailable_alert(self) -> None:
        snapshot_avail = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()
        report1 = analyze_snapshot(snapshot_avail, cfg, today=date(2026, 12, 2))
        _, state1 = diff_and_build_next_state(report1, load_state(Path("/nonexistent")), cfg)

        payload_no_taurus = json.loads(json.dumps(SAMPLE_RSI_PAYLOAD))
        payload_no_taurus["data"]["to"]["ships"] = [
            s for s in payload_no_taurus["data"]["to"]["ships"] if s["id"] != 46
        ]
        snapshot_gone = parse_snapshot(payload_no_taurus)
        report2 = analyze_snapshot(snapshot_gone, cfg, today=date(2026, 12, 3))
        events, _ = diff_and_build_next_state(report2, state1, cfg)
        self.assertEqual([e.kind for e in events], ["TARGET_UNAVAILABLE"])

    def test_payload_builders(self) -> None:
        snapshot = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()
        report = analyze_snapshot(snapshot, cfg, today=date(2026, 12, 2))
        events, _ = diff_and_build_next_state(report, load_state(Path("/nonexistent")), cfg)

        discord = build_discord_payload(events)
        self.assertEqual(len(discord["embeds"]), 1)
        self.assertIn("Marauder", discord["embeds"][0]["title"])

        telegram = build_telegram_text(events)
        self.assertIn("Marauder", telegram)
        self.assertIn("C1 Spirit", telegram)

    def test_web_export_strips_secrets_and_includes_catalog(self) -> None:
        snapshot = parse_snapshot(SAMPLE_RSI_PAYLOAD)
        cfg = make_config()
        cfg["notifications"]["discord"] = {
            "enabled": True,
            "webhook_url": "https://discord.com/api/webhooks/SECRET/TOKEN",
        }
        cfg["notifications"]["telegram"] = {
            "enabled": True,
            "bot_token": "123456:SECRET_TOKEN",
            "chat_id": "999999",
        }
        report = analyze_snapshot(snapshot, cfg, today=date(2026, 12, 2))
        _, next_state = diff_and_build_next_state(
            report,
            load_state(Path("/nonexistent")),
            cfg,
            now_utc=datetime(2026, 12, 2, tzinfo=timezone.utc),
        )
        payload = build_web_payload(
            snapshot=snapshot,
            report=report,
            config=cfg,
            recent_events=next_state["recent_events"],
            generated_at_utc=datetime(2026, 12, 2, tzinfo=timezone.utc),
        )

        serialized = json.dumps(payload)
        self.assertNotIn("SECRET", serialized)
        self.assertEqual(payload["stats"]["matching_warbonds"], 1)
        self.assertEqual(payload["stats"]["total_warbonds"], 2)
        self.assertEqual(len(payload["recent_events"]), 1)
        self.assertGreater(len(payload["catalog"]["from_ships"]), 0)
        self.assertEqual(sanitize_settings(cfg)["notifications"]["discord"], {"enabled": True})


class TestFetchRetry(unittest.TestCase):
    def _http_error(self, code: int, headers: dict | None = None) -> urllib.error.HTTPError:
        import email.message

        msg = email.message.Message()
        for key, value in (headers or {}).items():
            msg[key] = value
        return urllib.error.HTTPError(
            url="https://example.invalid/graphql",
            code=code,
            msg="error",
            hdrs=msg,
            fp=io.BytesIO(b"blocked"),
        )

    def test_retries_five_times_with_exponential_backoff_and_logs_status(self) -> None:
        errors = [self._http_error(403) for _ in range(5)]
        with (
            mock.patch("src.rsi_client.urllib.request.urlopen", side_effect=errors),
            mock.patch("src.rsi_client.time.sleep") as sleep,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            with self.assertRaises(RsiApiError) as ctx:
                fetch_store_snapshot()
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [5.0, 10.0, 20.0, 40.0])
        self.assertIn("HTTP 403", stderr.getvalue())
        self.assertIn("HTTP 403", str(ctx.exception))

    def test_retry_after_header_extends_wait(self) -> None:
        errors = [self._http_error(429, {"Retry-After": "60"}), self._http_error(429)]
        with (
            mock.patch("src.rsi_client.urllib.request.urlopen", side_effect=errors),
            mock.patch("src.rsi_client.time.sleep") as sleep,
            mock.patch("sys.stderr", new_callable=io.StringIO),
        ):
            with self.assertRaises(RsiApiError):
                fetch_store_snapshot(retries=2)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60.0])


class TestConsecutiveFetchFailures(unittest.TestCase):
    def test_isolated_failures_tolerated_until_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            argv = ["--config", "settings.json", "--state", str(state_path)]
            with mock.patch.object(
                ccu_watch, "fetch_store_snapshot", side_effect=RsiApiError("boom")
            ):
                # Runs 1 and 2: tolerated, counter persisted in state.
                self.assertEqual(ccu_watch.main(argv), 0)
                self.assertEqual(load_state(state_path)["consecutive_fetch_failures"], 1)
                self.assertEqual(ccu_watch.main(argv), 0)
                self.assertEqual(load_state(state_path)["consecutive_fetch_failures"], 2)
                # Run 3: threshold reached, workflow failure reported.
                self.assertEqual(ccu_watch.main(argv), 1)
                self.assertEqual(load_state(state_path)["consecutive_fetch_failures"], 3)


if __name__ == "__main__":
    unittest.main()
