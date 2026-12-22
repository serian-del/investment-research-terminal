"""Send the daily brief and new alerts somewhere you will see them.

Channels (each optional, configured only through environment variables / .env):
  macOS   a Notification Centre banner (INVTERM_NOTIFY_MACOS, on by default on a Mac)
  email   via your own SMTP account (INVTERM_SMTP_HOST, _PORT, _USER, _PASSWORD,
          INVTERM_NOTIFY_EMAIL_TO, optional INVTERM_NOTIFY_EMAIL_FROM)
  telegram  push to Telegram on your phone through your own bot (INVTERM_TELEGRAM_BOT_TOKEN, then
          `invterm telegram-setup`); the most reliable free option on iPhone
  ntfy    push to the free ntfy app on your phone (INVTERM_NTFY_TOPIC; pick a long random
          topic, it works like a password; INVTERM_NTFY_SERVER to self-host)

Push messages to ntfy carry no amounts unless you turn that on in Settings, because the
public ntfy server is a third party. Credentials are never logged or written to reports.
"""
from __future__ import annotations

import platform
import shutil
import smtplib
import subprocess
from dataclasses import dataclass
from email.message import EmailMessage

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.config import get_settings
from invterm.db import models as m
from invterm.db.session import get_setting, set_setting


@dataclass
class Message:
    title: str
    short: str        # one or two lines, no amounts
    detail: str       # full text (may include amounts; used for email)
    detail_private: str | None = None  # same as detail; kept separate for push channels
    priority: int = 4  # 4 high (the default: every message should pop up and sound), 5 urgent


LOUD = 4  # nothing goes to the phone below "high": a message nobody hears is a message nobody reads


def channels(settings=None) -> dict[str, bool]:
    st = settings or get_settings()
    return {
        "macos": bool(st.notify_macos) and platform.system() == "Darwin" and shutil.which("osascript") is not None,
        "email": bool(st.smtp_host and st.notify_email_to),
        "ntfy": bool(st.ntfy_topic and st.ntfy_topic.get_secret_value()),
        "telegram": bool(st.telegram_bot_token and st.telegram_bot_token.get_secret_value() and st.telegram_chat_id),
    }


def _esc(x: str) -> str:
    return x.replace("\\", "\\\\").replace('"', '\\"')


def send_macos(msg: Message) -> None:
    script = f'display notification "{_esc(msg.short[:230])}" with title "{_esc(msg.title[:80])}"'
    subprocess.run(["osascript", "-e", script], check=True, capture_output=True, timeout=15)


def send_email(msg: Message, settings=None) -> None:
    st = settings or get_settings()
    em = EmailMessage()
    em["Subject"] = msg.title
    em["From"] = st.notify_email_from or st.smtp_user or st.notify_email_to
    em["To"] = st.notify_email_to
    em.set_content(msg.detail)
    with smtplib.SMTP(st.smtp_host, st.smtp_port, timeout=30) as smtp:
        smtp.starttls()
        if st.smtp_user and st.smtp_password:
            smtp.login(st.smtp_user, st.smtp_password.get_secret_value())
        smtp.send_message(em)


def send_ntfy(msg: Message, include_amounts: bool, settings=None) -> None:
    st = settings or get_settings()
    body = msg.detail if include_amounts else msg.short
    r = requests.post(f"{st.ntfy_server.rstrip('/')}/{st.ntfy_topic.get_secret_value()}", data=body.encode("utf-8"),
                      headers={"Title": msg.title.encode("ascii", "ignore").decode(), "Tags": "chart_with_upwards_trend",
                               "Priority": str(min(max(int(msg.priority), LOUD), 5))},
                      timeout=20)
    r.raise_for_status()


TELEGRAM_API = "https://api.telegram.org"


def _tg(token: str, method: str, **params) -> dict:
    try:
        r = requests.post(f"{TELEGRAM_API}/bot{token}/{method}", json=params, timeout=20)
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"Telegram unreachable ({type(exc).__name__})") from None
    if not data.get("ok"):
        raise RuntimeError(f"Telegram said: {data.get('description', 'error')}")  # never includes the token
    return data


def send_telegram(msg: Message, include_amounts: bool, settings=None) -> None:
    st = settings or get_settings()
    body = msg.detail if include_amounts else msg.short
    text = f"{msg.title}\n{body}"[:4000]
    _tg(st.telegram_bot_token.get_secret_value(), "sendMessage", chat_id=st.telegram_chat_id, text=text,
        disable_web_page_preview=True, disable_notification=False)  # never silent, whatever the priority


def telegram_find_chat(token: str) -> tuple[str, str] | None:
    """The private chat that most recently messaged the bot: (chat id, first name)."""
    data = _tg(token, "getUpdates")
    for u in reversed(data.get("result", [])):
        chat = (u.get("message") or u.get("edited_message") or {}).get("chat") or {}
        if chat.get("type") == "private":
            return str(chat["id"]), chat.get("first_name") or ""
    return None


def send(msg: Message, settings=None, s: Session | None = None, only: set[str] | None = None) -> dict[str, str]:
    """Send on every configured channel. Returns {channel: 'sent' | 'error: …' | 'off'}."""
    st = settings or get_settings()
    on = channels(st)
    amounts = bool(get_setting(s, "notify_push_amounts", False)) if s is not None else False
    out = {}
    for ch, enabled in on.items():
        if only and ch not in only:
            continue
        if not enabled:
            out[ch] = "off"
            continue
        try:
            {"macos": lambda: send_macos(msg), "email": lambda: send_email(msg, st),
             "ntfy": lambda: send_ntfy(msg, amounts, st),
             "telegram": lambda: send_telegram(msg, amounts, st)}[ch]()
            out[ch] = "sent"
        except Exception as exc:  # noqa: BLE001 - never leak settings into the message
            # RuntimeError messages are written here to be safe to show (never contain keys)
            out[ch] = f"error: {exc}" if isinstance(exc, RuntimeError) else f"error: {type(exc).__name__}"
    return out


ALREADY_PUSHED = frozenset({
    "big_move", "index_move", "vix_high", "fx_move", "yield_move", "new_filing", "earnings_today",   # intraday
    "swing_stop_hit", "swing_stop_near", "swing_target", "swing_trail",  # swing (price rules are not here: the daily engine raises those too)
    "insider", "analyst", "ex_dividend", "dividend_paid",                                          # watchers
})


def build_daily_message(s: Session, valuation=None, report_path: str | None = None, min_severity: str = "warning"
                        ) -> Message | None:
    """New alerts since the last notification, plus a one-line portfolio summary."""
    last = int(get_setting(s, "notified_alert_id", 0) or 0)
    sev = {"info": 0, "warning": 1, "critical": 2}
    floor = sev.get(get_setting(s, "notify_min_severity", min_severity) or min_severity, 1)
    new = [a for a in s.scalars(select(m.AlertEvent).where(m.AlertEvent.id > last).order_by(m.AlertEvent.id))]
    if new:
        set_setting(s, "notified_alert_id", new[-1].id)
    # alerts the intraday watch and the insider/analyst/dividend watch already pushed are not sent twice
    shown = [a for a in new if sev.get(a.severity, 0) >= floor and a.kind not in ALREADY_PUSHED]
    lines, short = [], []
    if valuation is not None and valuation.total_base:
        chg = valuation.day_change_base
        lines.append(f"Portfolio £{valuation.total_base:,.2f}" + (f" (today {chg:+,.2f})" if chg is not None else "")
                     + f", cash £{valuation.cash_base:,.2f}.")
    if shown:
        short.append(f"{len(shown)} alert(s): " + "; ".join(f"{a.ticker or ''} {a.kind.replace('_', ' ')}".strip()
                                                           for a in shown[:4]))
        lines += ["", "Alerts:"] + [f"- {a.message}" for a in shown]
    else:
        short.append("No new alerts.")
    if report_path:
        lines += ["", f"Full report: {report_path}"]
    lines += ["", "Research only. Nothing was traded."]
    if not shown and get_setting(s, "notify_only_alerts", True):
        return None
    return Message("Evening wrap", " ".join(short), "\n".join(lines))
