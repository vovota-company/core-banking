"""Payment controls: sanctions screening, value dates (cut-off and business days)."""

import re
import unicodedata
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher

from django.conf import settings
from django.utils import timezone

NOISE = {"LTD", "LIMITED", "LLC", "INC", "CO", "CORP", "COMPANY", "SA", "SARL", "SPRL", "GMBH", "AG", "PLC", "THE",
         "AND", "OF", "MR", "MRS", "MS", "DR"}


def normalise(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().upper()
    return " ".join(t for t in re.split(r"[^A-Z0-9]+", text) if t and t not in NOISE)


def similarity(a: str, b: str) -> float:
    """1.0 for the same name in any word order (or one name fully inside the other), else the best of plain and
    sorted-word string similarity."""
    na, nb = normalise(a), normalise(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(na.split()), set(nb.split())
    if ta == tb or (len(tb) >= 2 and tb <= ta) or (len(ta) >= 2 and ta <= tb):
        return 1.0
    return max(SequenceMatcher(None, na, nb).ratio(),
               SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio())


def screen(names: list[str], countries: list[str]) -> list[dict]:
    """Possible matches against the active sanctions list and the high-risk country list."""
    from .models import SanctionsEntry

    hits = []
    risky = {c.upper() for c in settings.HIGH_RISK_COUNTRIES}
    for c in sorted({c.upper() for c in countries if c}):
        if c in risky:
            hits.append({"type": "country", "value": c, "list": "High-risk countries", "score": 1.0})
    names = [n for n in names if n and n.strip()]
    if not names:
        return hits
    threshold = settings.SANCTIONS_MATCH_THRESHOLD
    for entry in SanctionsEntry.objects.filter(is_active=True).only("name", "aliases", "source", "list_ref"):
        for listed in [entry.name, *[a for a in entry.aliases.split(";") if a.strip()]]:
            for name in names:
                score = similarity(name, listed)
                if score >= threshold:
                    hits.append({"type": "name", "value": name, "listed": listed.strip(), "list": entry.source,
                                 "ref": entry.list_ref, "score": round(score, 2)})
    return hits


# ------------------------------------------------------------------ value dates
def is_business_day(day: date) -> bool:
    return day.weekday() < 5 and day.isoformat() not in set(settings.BANK_HOLIDAYS)


def next_business_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_business_day(day):
        day += timedelta(days=1)
    return day


def cutoff_for(currency: str) -> time:
    hours, minutes = (int(x) for x in settings.SWIFT_CUTOFFS.get(currency, settings.SWIFT_CUTOFF_DEFAULT).split(":"))
    return time(hours, minutes)


def value_date(currency: str, now: datetime | None = None) -> date:
    """Today if it is a business day and before the currency's cut-off (bank's local time), else the next one."""
    now = timezone.localtime(now or timezone.now())
    if is_business_day(now.date()) and now.time() < cutoff_for(currency):
        return now.date()
    return next_business_day(now.date())
