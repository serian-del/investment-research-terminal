"""ISA allowance tracking. Subscriptions are what you record; nothing is inferred from balances."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from invterm.db import models as m
from invterm.db.session import get_setting

DEFAULT_ALLOWANCE = 20_000.0  # UK annual ISA allowance (GBP); editable in Settings as "isa_allowance"


def tax_year(d: date | None = None) -> tuple[date, date]:
    """UK tax year containing `d`: 6 April to 5 April."""
    d = d or date.today()
    start_year = d.year if (d.month, d.day) >= (4, 6) else d.year - 1
    return date(start_year, 4, 6), date(start_year + 1, 4, 5)


def tax_year_label(d: date | None = None) -> str:
    a, b = tax_year(d)
    return f"{a.year}/{str(b.year)[-2:]}"


@dataclass
class IsaStatus:
    tax_year: str
    start: date
    end: date
    allowance: float
    subscribed: float                # counts toward the allowance: paid in less taken out
    remaining: float
    days_left: int
    entries: list[dict]
    paid_in: float = 0.0
    taken_out: float = 0.0
    through: date | None = None      # the last day a broker statement covers, if one has been added
    covered: list[dict] = field(default_factory=list)   # entries typed in that the statement now covers

    @property
    def used_pct(self) -> float:
        return self.subscribed / self.allowance * 100 if self.allowance else 0.0

    @property
    def source(self) -> str:
        if self.through is None:
            return "what you recorded"
        return f"your Revolut statement up to {self.through:%d %b %Y}" + (
            " and what you recorded since" if any(e["source"] == "recorded" for e in self.entries) else "")


def allowance(s: Session) -> float:
    return float(get_setting(s, "isa_allowance", DEFAULT_ALLOWANCE) or DEFAULT_ALLOWANCE)


def record_subscription(s: Session, amount: float, paid_on: date | None = None, account: str = "Stocks & Shares ISA",
                        note: str | None = None) -> m.IsaSubscription:
    if amount <= 0:
        raise ValueError("subscription must be positive")
    row = m.IsaSubscription(paid_on=paid_on or date.today(), amount=round(float(amount), 2), account=account, note=note)
    s.add(row)
    s.flush()
    return row


STATEMENT_SOURCES = ("revolut_statement",)
OVERLAP_DAYS = 3   # a figure typed in within this many days of the statement's last line is the same money


def _statement_cash(s: Session) -> tuple[list[m.Transaction], date | None]:
    """Money paid into and taken out of ISA accounts according to broker statements, and the last day covered."""
    rows = [t for t in s.scalars(select(m.Transaction).where(m.Transaction.source.in_(STATEMENT_SOURCES))
                                 .order_by(m.Transaction.ts)) if is_isa(t.account)]
    through = max((t.ts.date() for t in rows), default=None)
    return [t for t in rows if t.type in ("CASH_IN", "CASH_OUT") and t.amount], through


def isa_status(s: Session, on: date | None = None) -> IsaStatus:
    """How much of this tax year's allowance is used. Where a broker statement has been added, its top-ups and
    withdrawals are the record (a flexible ISA gives allowance back for money taken out in the same tax year);
    anything typed in after the statement's last day is added on top. Nothing is inferred from balances."""
    on = on or date.today()
    a, b = tax_year(on)
    cash, through = _statement_cash(s)
    entries, covered = [], []
    for t in cash:
        d = t.ts.date()
        if a <= d <= b:
            out = t.type == "CASH_OUT"
            entries.append({"id": None, "date": d, "amount": round(-abs(t.amount) if out else abs(t.amount), 2),
                            "account": t.account, "note": "taken out" if out else "paid in", "source": "statement"})
    rows = list(s.scalars(select(m.IsaSubscription).where(m.IsaSubscription.paid_on >= a, m.IsaSubscription.paid_on <= b)
                          .order_by(m.IsaSubscription.paid_on)))
    for r in rows:
        e = {"id": r.id, "date": r.paid_on, "amount": r.amount, "account": r.account, "note": r.note,
             "source": "recorded"}
        if through is not None and (r.paid_on - through).days <= OVERLAP_DAYS:
            covered.append(e)
        else:
            entries.append(e)
    entries.sort(key=lambda e: e["date"])
    paid = round(sum(e["amount"] for e in entries if e["amount"] > 0), 2)
    out = round(-sum(e["amount"] for e in entries if e["amount"] < 0), 2)
    total = round(max(paid - out, 0.0), 2)
    al = allowance(s)
    return IsaStatus(tax_year_label(on), a, b, al, total, round(max(al - total, 0.0), 2), (b - on).days, entries,
                     paid, out, through, covered)


# --------------------------------------------------------------------------- the monthly plan
@dataclass
class IsaPlan:
    monthly: float                   # what the schedule pays in each month
    dates: list[date]                # the payment days left before the deadline
    schedule: list[dict]             # date, pay in, paid in so far, allowance left
    to_fill: float | None            # the monthly amount that would use the whole allowance
    pace: float | None               # what you have averaged per month so far this tax year
    projected: float                 # paid in by the deadline on this schedule
    unused: float                    # allowance that would expire unused

    @property
    def fills(self) -> bool:
        return self.unused < 0.005


def pay_dates(today: date, end: date, day: int = 1) -> list[date]:
    """Every `day` of the month after today, up to the deadline."""
    day = min(max(int(day), 1), 28)
    out, y, mth = [], today.year, today.month
    while True:
        d = date(y, mth, day)
        if d > end:
            return out
        if d > today:
            out.append(d)
        y, mth = (y + 1, 1) if mth == 12 else (y, mth + 1)


def monthly_pace(st: IsaStatus, today: date | None = None) -> float | None:
    """Your average net payment per month since the first one this tax year (at least one month)."""
    today = today or date.today()
    first = min((e["date"] for e in st.entries if e["amount"] > 0), default=None)
    if first is None or st.subscribed <= 0:
        return None
    return round(st.subscribed / max((today - first).days / 30.44, 1.0), 2)


def plan_settings(s: Session) -> tuple[float | None, int]:
    """(the monthly amount you chose, or None; the day of the month you pay in)."""
    amt = get_setting(s, "isa_monthly_plan", None)
    return (float(amt) if amt else None), int(get_setting(s, "isa_pay_day", 1) or 1)


def build_plan(st: IsaStatus, monthly: float | None = None, today: date | None = None, day: int = 1) -> IsaPlan:
    """A month-by-month schedule to the deadline. `monthly` is YOUR figure; without one the schedule is empty
    and only the two reference numbers are given (what fills the allowance, and your pace so far)."""
    today = today or date.today()
    dates = pay_dates(today, st.end, day)
    to_fill = round(st.remaining / len(dates), 2) if dates and st.remaining > 0 else None
    monthly = max(float(monthly or 0.0), 0.0)
    paid, left, rows = st.subscribed, st.remaining, []
    for d in dates:
        pay = round(min(monthly, left), 2)   # never past the allowance
        paid, left = round(paid + pay, 2), round(left - pay, 2)
        rows.append({"date": d, "pay in £": pay, "paid in so far £": paid, "allowance left £": left})
    return IsaPlan(monthly, dates, rows if monthly > 0 else [], to_fill, monthly_pace(st, today), paid, left)


def topup_alert(s: Session, on: date | None = None) -> bool:
    """On or after your pay day each month: one reminder, only if you have set a monthly plan."""
    from invterm.db.models import AlertEvent

    on = on or date.today()
    monthly, day = plan_settings(s)
    if not monthly or on.day < min(day, 28):
        return False
    st = isa_status(s, on)
    if st.remaining <= 0 or any(e["amount"] > 0 and e["date"].year == on.year and e["date"].month == on.month
                                for e in st.entries):
        return False   # nothing left to use, or already paid in this month
    key = f"isa-topup|{on:%Y-%m}"
    if s.scalar(select(AlertEvent.id).where(AlertEvent.dedupe_key == key)):
        return False
    left = len(pay_dates(on, st.end, day)) + 1
    s.add(AlertEvent(kind="isa_topup", severity="warning", dedupe_key=key,
                     message=f"ISA top-up day: your plan is £{min(monthly, st.remaining):,.0f} this month. "
                             f"£{st.remaining:,.0f} of the {st.tax_year} allowance is left, with {left} monthly "
                             f"payment{'s' if left != 1 else ''} to go before {st.end:%d %B}."))
    s.flush()
    return True


def is_isa(account: str | None) -> bool:
    return bool(account) and "ISA" in account.upper()


def deadline_alert(s: Session, on: date | None = None) -> bool:
    """From 1 March to 5 April: one reminder per tax year if allowance is unused."""
    from invterm.db.models import AlertEvent

    on = on or date.today()
    a, b = tax_year(on)
    if not (date(b.year, 3, 1) <= on <= b):
        return False
    st = isa_status(s, on)
    if st.remaining <= 0:
        return False
    key = f"isa-deadline|{st.tax_year}"
    if s.scalar(select(AlertEvent.id).where(AlertEvent.dedupe_key == key)):
        return False
    s.add(AlertEvent(kind="isa_deadline", severity="warning", dedupe_key=key,
                     message=f"£{st.remaining:,.0f} of your {st.tax_year} ISA allowance is unused and expires on "
                             f"{b:%d %B}. Consider a top-up or a Bed & ISA move (see the Tax page)."))
    s.flush()
    return True
