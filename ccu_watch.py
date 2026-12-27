#!/usr/bin/env python3
"""SC_CCUWatch: Star Citizen Warbond CCU & Target Ship Monitor."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from src.analyzer import AnalysisReport, WarbondDeal, analyze_snapshot
from src.notifier import NotificationError, format_events_console, send_notifications
from src.rsi_client import RsiApiError, fetch_store_snapshot
from src.state import AlertEvent, diff_and_build_next_state, load_state, save_state
from src.web_export import build_web_payload, write_web_payload

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_SETTINGS_PATH = BASE_DIR / "settings.json"
DEFAULT_STATE_PATH = BASE_DIR / "state.json"

# RSI occasionally rejects a run outright (fast HTTP error on every retry).
# Tolerate isolated fetch failures so one bad run does not fail the whole
# workflow; only report failure after this many consecutive failed runs.
# At the 6-hour schedule, 3 means roughly 12-18 hours of outage.
MAX_CONSECUTIVE_FETCH_FAILURES = 3


def resolve_config_path(explicit_path: Path | None) -> Path:
    if explicit_path is not None:
        return explicit_path
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    return DEFAULT_SETTINGS_PATH


def load_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        example = BASE_DIR / "config.example.json"
        raise FileNotFoundError(
            f"설정 파일을 찾을 수 없습니다: {config_path}\n"
            f"먼저 {example.name}을 복사해 {config_path.name}을 만들어 주세요."
        )
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _format_deal_line(deal: WarbondDeal, show_reasons: bool = False) -> str:
    src = deal.primary_source
    if src is not None:
        tag = "상시" if src.is_always_available else "한정"
        roi = (deal.discount_cents / src.cash_cost_cents * 100) if src.cash_cost_cents > 0 else 0
        src_part = (
            f"{src.name} (${src.msrp_usd:.0f}, {tag}) -> {deal.target_name} "
            f"| 실결제 ${src.cash_cost_usd:.0f}, 할인 ${deal.discount_usd:.0f} (효율 {roi:.0f}%)"
        )
    else:
        src_part = f"(추천 출발 함선 없음) -> {deal.target_name} | 할인 ${deal.discount_usd:.0f}"

    base = (
        f"- {deal.target_name} [정가 ${deal.target_msrp_usd:.0f} -> WB ${deal.warbond_price_usd:.0f}, "
        f"-${deal.discount_usd:.0f}] | {src_part}"
    )
    if show_reasons and deal.filter_reasons:
        base += f"\n    제외 사유: {', '.join(deal.filter_reasons)}"
    return base


def print_status(report: AnalysisReport, config: dict[str, Any], show_all_warbonds: bool = False) -> None:
    account = config.get("account") or {}
    filters = config.get("filters") or {}
    owned_ccus = account.get("owned_ccus") or []

    print("=== SC_CCUWatch 현재 스토어 리포트 ===")
    print(
        f"출발 자산: {account.get('base_ship_name', 'Skylark')} "
        f"(${float(account.get('base_ship_msrp_usd', 45)):.0f} LTI) | "
        f"필터: ${float(filters.get('min_target_msrp_usd', 45)):.0f} 초과 ~ "
        f"${float(filters.get('max_target_msrp_usd', 200)):.0f} "
        f"{'이하' if filters.get('max_target_inclusive', True) else '미만'}, "
        f"할인 >= ${float(filters.get('min_discount_usd', 5)):.0f}, "
        f"상시 출발 필수={filters.get('require_always_available_from', True)}"
    )

    if owned_ccus:
        total_paid = sum(float(c.get("paid_usd", 0)) for c in owned_ccus)
        print(f"보유 CCU: {len(owned_ccus)}개 (누적 결제액 ${total_paid:.0f})")
        for c in owned_ccus:
            print(f"  * {c.get('from')} -> {c.get('to')} (결제 ${float(c.get('paid_usd', 0)):.0f})")

    print()
    ts = report.target_status
    if ts is not None:
        status_str = "판매 중" if ts.available else "판매 중단/품절"
        msrp_str = f"${ts.current_msrp_cents / 100:.0f}" if ts.current_msrp_cents is not None else "미확인"
        wb_str = f" / WB ${ts.warbond_price_cents / 100:.0f}" if ts.has_warbond and ts.warbond_price_cents else ""
        dday_str = f" | 단종 예정 {ts.deadline_date} (D-{ts.days_until_deadline})" if ts.deadline_date else ""
        kit_str = " [최종 킷 확보 완료]" if ts.target_kit_secured else " [최종 킷 미확보]"
        print(f"[목표 함선] {ts.name}: {status_str} (정가 {msrp_str}{wb_str}){dday_str}{kit_str}")
        if ts.recommended_final_from_ships:
            names = ", ".join(
                f"{s.name} (${s.msrp_usd:.0f}, 차액 ${s.cash_cost_usd:.0f})"
                for s in ts.recommended_final_from_ships
            )
            print(f"  추천 최종 킷 출발(상시): {names}")
        print()

    print(f"[조건 일치 워본드 CCU: {len(report.matching_warbonds)}건]")
    if report.matching_warbonds:
        for deal in report.matching_warbonds:
            print(_format_deal_line(deal))
            if len(deal.best_always_available_sources) > 1:
                alts = ", ".join(s.name for s in deal.best_always_available_sources)
                print(f"    동일 가격대 상시 출발 후보: {alts}")
    else:
        print("  현재 필터 조건에 맞는 워본드 CCU가 없습니다.")

    if show_all_warbonds:
        print()
        print(f"[스토어 전체 워본드 CCU: {len(report.all_warbonds)}건]")
        if report.all_warbonds:
            for deal in report.all_warbonds:
                print(_format_deal_line(deal, show_reasons=not deal.matches_filter))
        else:
            print("  현재 판매 중인 워본드 CCU가 없습니다.")


def run_test_notify(config: dict[str, Any]) -> int:
    test_event = AlertEvent(
        kind="NEW_WARBOND",
        severity="info",
        title="[테스트 알림] SC_CCUWatch 연결 확인",
        summary="Discord / Telegram 알림 설정이 정상적으로 작동합니다.",
        details={
            "target_name": "Test Ship",
            "target_msrp_usd": 150.0,
            "warbond_price_usd": 135.0,
            "discount_usd": 15.0,
            "recommended_from": "C1 Spirit ($125)",
            "cash_cost_usd": 10.0,
            "roi_pct": 150.0,
            "upgrade_url": "https://robertsspaceindustries.com/pledge",
        },
    )
    results = send_notifications([test_event], config, dry_run=False)
    if not results:
        print("활성화된 알림 채널이 없습니다. config.json의 notifications.discord / telegram.enabled를 확인하세요.")
        return 1
    for line in results:
        print(line)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Star Citizen Warbond CCU 감시 및 알림 도구"
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=None,
        help="설정 JSON 파일 경로 (기본: config.json -> 없으면 settings.json)",
    )
    parser.add_argument(
        "-s", "--state", type=Path, default=DEFAULT_STATE_PATH, help="상태 저장 JSON 파일 경로"
    )
    parser.add_argument(
        "--export-web",
        type=Path,
        default=None,
        help="GitHub Pages 대시보드용 JSON 파일 출력 경로 (예: docs/data/latest.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="알림 전송 및 state.json 저장 없이 감지 결과만 출력",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="현재 스토어 상태를 state.json에 초기 저장(알림 미발송)",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="현재 필터 일치 워본드 및 목표 함선 상태를 콘솔에 출력",
    )
    parser.add_argument(
        "--all-warbonds",
        action="store_true",
        help="필터를 무시하고 스토어 전체 워본드 CCU 목록까지 함께 출력",
    )
    parser.add_argument(
        "--test-notify",
        action="store_true",
        help="설정된 Discord/Telegram 채널로 테스트 알림 전송",
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="새 이벤트가 없을 때 콘솔 출력 생략 (cron용)"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        config_path = resolve_config_path(args.config)
        config = load_config(config_path)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if args.test_notify:
        try:
            return run_test_notify(config)
        except NotificationError as exc:
            print(f"[ERROR] 테스트 알림 실패: {exc}", file=sys.stderr)
            return 1

    try:
        snapshot = fetch_store_snapshot()
    except RsiApiError as exc:
        print(f"[ERROR] RSI API 조회 실패: {exc}", file=sys.stderr)
        if args.dry_run or args.status or args.all_warbonds or args.init:
            return 1
        # Count consecutive failures in the state file. The workflow commits
        # the state file after a successful (exit 0) run, so the counter
        # survives between runs. Previous data (latest.json) is left as is.
        try:
            state = load_state(args.state)
        except (OSError, json.JSONDecodeError):
            return 1
        failures = int(state.get("consecutive_fetch_failures") or 0) + 1
        state["consecutive_fetch_failures"] = failures
        save_state(args.state, state)
        if failures >= MAX_CONSECUTIVE_FETCH_FAILURES:
            print(
                f"[ERROR] RSI API 조회가 {failures}회 연속 실패했습니다.",
                file=sys.stderr,
            )
            return 1
        print(
            f"[WARN] RSI API 조회 실패 {failures}/{MAX_CONSECUTIVE_FETCH_FAILURES}회 연속. "
            "이전 데이터를 유지하고 이번 실행은 성공으로 처리합니다.",
            file=sys.stderr,
        )
        return 0

    now_utc = datetime.now(timezone.utc)
    report = analyze_snapshot(snapshot, config, today=date.today())

    if args.status or args.all_warbonds:
        print_status(report, config, show_all_warbonds=args.all_warbonds)
        if args.export_web:
            prev_state = load_state(args.state)
            payload = build_web_payload(
                snapshot=snapshot,
                report=report,
                config=config,
                recent_events=prev_state.get("recent_events"),
                generated_at_utc=now_utc,
            )
            write_web_payload(args.export_web, payload)
            print(f"\n웹 대시보드 데이터 저장 완료: {args.export_web}")
        return 0

    prev_state = load_state(args.state)
    events, next_state = diff_and_build_next_state(
        report=report,
        prev_state=prev_state,
        config=config,
        now_utc=now_utc,
    )

    if args.init:
        save_state(args.state, next_state)
        if args.export_web:
            payload = build_web_payload(
                snapshot=snapshot,
                report=report,
                config=config,
                recent_events=next_state.get("recent_events"),
                generated_at_utc=now_utc,
            )
            write_web_payload(args.export_web, payload)
        print(
            f"초기 상태를 저장했습니다: {args.state} "
            f"(현재 조건 일치 워본드 {len(report.matching_warbonds)}건)"
        )
        return 0

    if args.dry_run:
        print("=== DRY-RUN 결과 ===")
        print(format_events_console(events))
        if events:
            for line in send_notifications(events, config, dry_run=True):
                print(f"  -> {line}")
        return 0

    if events:
        if not args.quiet:
            print(format_events_console(events))
        try:
            results = send_notifications(events, config, dry_run=False)
            if not args.quiet:
                for line in results:
                    print(f"  -> {line}")
        except NotificationError as exc:
            print(f"[ERROR] 알림 전송 실패 (다음 실행 시 재시도하도록 state 미갱신): {exc}", file=sys.stderr)
            return 1
    elif not args.quiet:
        print(
            f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] "
            f"신규 알림 없음 (현재 조건 일치 워본드 {len(report.matching_warbonds)}건)"
        )

    save_state(args.state, next_state)
    if args.export_web:
        payload = build_web_payload(
            snapshot=snapshot,
            report=report,
            config=config,
            recent_events=next_state.get("recent_events"),
            generated_at_utc=now_utc,
        )
        write_web_payload(args.export_web, payload)
        if not args.quiet:
            print(f"웹 대시보드 데이터 저장 완료: {args.export_web}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
