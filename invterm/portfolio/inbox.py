"""Statement inbox: drop each month's Revolut statement (or a holdings export) into one folder.

The daily job (or the Portfolio page) notices new files and prepares a preview showing what
changed since last time. Nothing is written until you approve the preview, and a file you
dismiss is never offered again.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.config import get_settings
from invterm.db import models as m
from invterm.db.session import get_setting, set_setting
from invterm.portfolio.service import _tx_key, active_holdings, commit_preview

SUFFIXES = {".csv", ".xlsx", ".xls"}


@dataclass
class InboxFile:
    path: Path
    digest: str
    status: str            # new | pending | imported | dismissed
    guessed_account: str | None


@dataclass
class StatementDiff:
    account: str
    source_type: str
    new: list[dict] = field(default_factory=list)
    changed: list[dict] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)   # held in this account but not in the file
    new_transactions: int = 0
    known_transactions: int = 0
    issues: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.new or self.changed or self.missing or self.new_transactions)


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:20]


def _state(s: Session) -> dict:
    return dict(get_setting(s, "inbox_files", {}) or {})


def guess_account(path: Path, accounts: list[str]) -> str | None:
    name = path.name.lower()
    if "isa" in name:
        return next((a for a in accounts if "ISA" in a.upper()), "Stocks & Shares ISA")
    if "gia" in name or "general" in name:
        return next((a for a in accounts if "GENERAL" in a.upper()), "General Investment")
    return None


def scan_inbox(s: Session, folder: Path | None = None) -> list[InboxFile]:
    from invterm.portfolio.service import known_accounts

    folder = Path(folder or get_settings().statement_inbox)
    folder.mkdir(parents=True, exist_ok=True)
    st = _state(s)
    out = []
    accts = known_accounts(s)
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() not in SUFFIXES or p.name.startswith("."):
            continue
        d = _digest(p)
        rec = st.get(d)
        status = rec["status"] if rec else "new"
        if status == "new":
            st[d] = {"file": p.name, "status": "pending", "seen": datetime.now(timezone.utc).isoformat()}
            status = "new"
        out.append(InboxFile(p, d, status, guess_account(p, accts)))
    set_setting(s, "inbox_files", st)
    return out


def pending(s: Session, folder: Path | None = None) -> list[InboxFile]:
    return [f for f in scan_inbox(s, folder) if f.status in ("new", "pending")]


def preview(s: Session, ds, f: InboxFile | Path, account: str):
    from invterm.portfolio.importers import parse_file
    from invterm.portfolio.validation import validate

    path = f.path if isinstance(f, InboxFile) else Path(f)
    parsed = parse_file(path)
    for r in parsed.rows:
        if not r.account:
            r.account = account
    pv = validate(parsed, ds, {h.ticker for h in active_holdings(s)})
    return pv, diff(s, pv, account)


def diff(s: Session, pv, account: str) -> StatementDiff:
    held = {h.ticker: h for h in active_holdings(s) if (h.account or "Main") == account}
    out = StatementDiff(account, pv.parse.source_type, issues=pv.counts, notes=list(pv.parse.notes))
    seen = set()
    for r in pv.rows:
        if (r.account or account) != account:
            continue
        t = (r.ticker or "").upper()
        seen.add(t)
        h = held.get(t)
        if h is None:
            out.new.append({"ticker": t, "shares": r.shares, "avg_price": r.avg_price, "currency": r.currency})
        elif abs((r.shares or 0) - h.shares) > 1e-6 or (r.avg_price is not None and h.avg_price is not None
                                                        and abs(r.avg_price - h.avg_price) > 1e-4):
            out.changed.append({"ticker": t, "shares_before": h.shares, "shares_after": r.shares,
                                "avg_before": h.avg_price, "avg_after": r.avg_price})
        else:
            out.unchanged.append(t)
    for t, h in held.items():
        if t not in seen:
            out.missing.append({"ticker": t, "shares": h.shares})
    known = {_tx_key(x.ts, x.ticker, x.type, x.quantity, x.amount) for x in s.scalars(select(m.Transaction))}
    for t in pv.parse.transactions:
        k = _tx_key(t.ts or datetime.now(timezone.utc), t.ticker, t.type, t.quantity, t.amount)
        if k in known:
            out.known_transactions += 1
        else:
            out.new_transactions += 1
    if out.missing and pv.parse.source_type == "revolut_statement":
        out.notes.append("holdings missing from a statement are usually ones bought before the statement period: "
                         "keep 'merge' unless you sold them")
    return out


def approve(s: Session, ds, f: InboxFile, account: str, mode: str = "merge", acknowledge_warnings: bool = False):
    """Write the previewed file. Only ever called from a person's click or a CLI command with --commit."""
    pv, _ = preview(s, ds, f, account)
    res = commit_preview(s, pv, mode=mode, acknowledge_warnings=acknowledge_warnings, filename=f.path.name,
                         default_account=account)
    st = _state(s)
    st[f.digest] = {**st.get(f.digest, {"file": f.path.name}), "status": "imported",
                    "at": datetime.now(timezone.utc).isoformat(), "account": account, "batch": res.batch_id}
    set_setting(s, "inbox_files", st)
    return res


def dismiss(s: Session, f: InboxFile) -> None:
    st = _state(s)
    st[f.digest] = {**st.get(f.digest, {"file": f.path.name}), "status": "dismissed",
                    "at": datetime.now(timezone.utc).isoformat()}
    set_setting(s, "inbox_files", st)


def inbox_alerts(s: Session) -> int:
    """Raise one info alert per new file so the daily brief mentions it."""
    n = 0
    for f in scan_inbox(s):
        if f.status != "new":
            continue
        key = f"inbox|{f.digest}"
        if not s.scalar(select(m.AlertEvent.id).where(m.AlertEvent.dedupe_key == key)):
            s.add(m.AlertEvent(kind="statement", severity="warning", dedupe_key=key,
                               message=f"New statement waiting for review: {f.path.name} (Holdings & Import → Statement inbox)"))
            n += 1
    s.flush()
    return n
