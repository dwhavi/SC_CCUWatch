"""Notification senders for Discord Webhooks, Telegram Bot API, and console output."""

from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.request
from typing import Any

from src.state import AlertEvent

SEVERITY_COLORS = {
    "deal": 0x2ECC71,      # Green
    "info": 0x3498DB,      # Blue
    "warning": 0xF39C12,   # Orange
    "critical": 0xE74C3C,  # Red
}


class NotificationError(RuntimeError):
    """Raised when sending a webhook/bot notification fails."""


def _post_json(url: str, payload: dict[str, Any], timeout_sec: int = 15) -> None:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "SC_CCUWatch/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            if resp.status >= 400:
                raise NotificationError(f"HTTP {resp.status} from {url}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise NotificationError(f"HTTP {exc.code} from endpoint: {body}") from exc
    except urllib.error.URLError as exc:
        raise NotificationError(f"Network error sending notification: {exc}") from exc


def build_discord_payload(events: list[AlertEvent]) -> dict[str, Any]:
    embeds: list[dict[str, Any]] = []
    for ev in events[:10]:  # Discord allows up to 10 embeds per message
        fields: list[dict[str, Any]] = []
        d = ev.details
        if ev.kind in ("NEW_WARBOND", "UPDATED_WARBOND"):
            fields.append(
                {
                    "name": "가격 / 할인",
                    "value": (
                        f"워본드 **${d['warbond_price_usd']:.0f}** "
                        f"(정가 ${d['target_msrp_usd']:.0f} / **-${d['discount_usd']:.0f}**)"
                    ),
                    "inline": True,
                }
            )
            if d.get("cash_cost_usd") is not None:
                roi = f" (효율 {d['roi_pct']:.0f}%)" if d.get("roi_pct") is not None else ""
                fields.append(
                    {
                        "name": "추천 출발 함선 (상시)",
                        "value": f"{d['recommended_from']}\n실결제 **${d['cash_cost_usd']:.0f}**{roi}",
                        "inline": True,
                    }
                )
            fields.append(
                {
                    "name": "스토어 바로가기",
                    "value": f"[RSI Ship Upgrades]({d.get('upgrade_url', 'https://robertsspaceindustries.com/pledge')})",
                    "inline": False,
                }
            )
        elif ev.kind == "TARGET_DEADLINE":
            fields.append(
                {
                    "name": "단종 예정일",
                    "value": f"{d.get('deadline_date')} (D-{d.get('days_until_deadline')})",
                    "inline": True,
                }
            )
            fields.append(
                {
                    "name": "추천 최종 업그레이드 출발 함선",
                    "value": str(d.get("recommended_final_from", "확인 필요")),
                    "inline": True,
                }
            )

        embed: dict[str, Any] = {
            "title": ev.title,
            "description": ev.summary,
            "color": SEVERITY_COLORS.get(ev.severity, 0x95A5A6),
        }
        if fields:
            embed["fields"] = fields
        embeds.append(embed)

    return {
        "username": "SC CCU Watch",
        "embeds": embeds,
    }


def build_telegram_text(events: list[AlertEvent]) -> str:
    lines: list[str] = ["<b>🚀 Star Citizen CCU 알림</b>", ""]
    for ev in events:
        icon = {
            "deal": "🟢",
            "info": "🔵",
            "warning": "🟠",
            "critical": "🔴",
        }.get(ev.severity, "⚪")
        lines.append(f"{icon} <b>{html.escape(ev.title)}</b>")
        lines.append(html.escape(ev.summary))
        d = ev.details
        if ev.kind in ("NEW_WARBOND", "UPDATED_WARBOND"):
            if d.get("recommended_from") and d.get("cash_cost_usd") is not None:
                roi = f" | 효율 {d['roi_pct']:.0f}%" if d.get("roi_pct") is not None else ""
                lines.append(
                    f"• 추천 출발(상시): <code>{html.escape(str(d['recommended_from']))}</code> "
                    f"(실결제 <b>${d['cash_cost_usd']:.0f}</b>{roi})"
                )
            lines.append('• <a href="https://robertsspaceindustries.com/pledge">RSI Pledge Store 열기</a>')
        lines.append("")
    return "\n".join(lines).strip()


def _resolve_secret(cfg_value: str | None, env_var: str) -> str:
    val = (cfg_value or "").strip()
    if val and not val.startswith("YOUR_"):
        return val
    return os.environ.get(env_var, "").strip()


def send_notifications(
    events: list[AlertEvent],
    config: dict[str, Any],
    dry_run: bool = False,
) -> list[str]:
    """Dispatch events to all enabled notification channels. Returns status messages."""
    if not events:
        return []

    results: list[str] = []
    notify_cfg = config.get("notifications") or {}

    # Discord
    discord_cfg = notify_cfg.get("discord") or {}
    if discord_cfg.get("enabled", False):
        webhook_url = _resolve_secret(discord_cfg.get("webhook_url"), "SC_DISCORD_WEBHOOK_URL")
        if not webhook_url:
            results.append("Discord: enabled=true 이지만 webhook_url(또는 SC_DISCORD_WEBHOOK_URL)이 비어 있습니다.")
        elif dry_run:
            results.append(f"Discord (dry-run): {len(events)}건 전송 예정")
        else:
            # Chunk into batches of 10 embeds
            for i in range(0, len(events), 10):
                payload = build_discord_payload(events[i : i + 10])
                _post_json(webhook_url, payload)
            results.append(f"Discord: {len(events)}건 전송 완료")

    # Telegram
    tg_cfg = notify_cfg.get("telegram") or {}
    if tg_cfg.get("enabled", False):
        bot_token = _resolve_secret(tg_cfg.get("bot_token"), "SC_TELEGRAM_BOT_TOKEN")
        chat_id = _resolve_secret(tg_cfg.get("chat_id"), "SC_TELEGRAM_CHAT_ID")
        if not bot_token or not chat_id:
            results.append(
                "Telegram: enabled=true 이지만 bot_token/chat_id(또는 환경변수)가 비어 있습니다."
            )
        elif dry_run:
            results.append(f"Telegram (dry-run): {len(events)}건 전송 예정")
        else:
            api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            text = build_telegram_text(events)
            # Telegram max message length is 4096 chars
            if len(text) > 4000:
                text = text[:3980] + "\n...(생략됨)"
            _post_json(
                api_url,
                {
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            results.append(f"Telegram: {len(events)}건 전송 완료")

    return results


def format_events_console(events: list[AlertEvent]) -> str:
    if not events:
        return "새로운 알림 이벤트가 없습니다."
    lines: list[str] = []
    for ev in events:
        lines.append(f"[{ev.kind}] {ev.title}")
        lines.append(f"  {ev.summary}")
        d = ev.details
        if ev.kind in ("NEW_WARBOND", "UPDATED_WARBOND") and d.get("recommended_from"):
            roi = f", 효율 {d['roi_pct']:.0f}%" if d.get("roi_pct") is not None else ""
            lines.append(
                f"  추천 상시 출발 함선: {d['recommended_from']} "
                f"(실결제 ${d['cash_cost_usd']:.0f}, 할인 ${d['discount_usd']:.0f}{roi})"
            )
    return "\n".join(lines)
