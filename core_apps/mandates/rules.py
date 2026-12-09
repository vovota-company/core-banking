"""Parse and apply signing rules.

Text form, one band per line, amounts ascending, the last line 'above':
    5000: any 1
    50000: A1 + B1
    above: A2
"""

from decimal import Decimal, InvalidOperation


class RuleError(ValueError):
    pass


def parse(text: str) -> list[dict]:
    bands, previous = [], Decimal("-1")
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if not lines:
        raise RuleError("Enter at least one rule, e.g. 'above: any 1'.")
    for i, line in enumerate(lines):
        if ":" not in line:
            raise RuleError(f"Line {i + 1}: write 'amount: rule', e.g. '5000: any 1'.")
        limit, rule = (x.strip().lower() for x in line.split(":", 1))
        if limit == "above":
            up_to = None
            if i != len(lines) - 1:
                raise RuleError("'above' must be the last line.")
        else:
            try:
                up_to = Decimal(limit.replace(",", ""))
            except InvalidOperation:
                raise RuleError(f"Line {i + 1}: '{limit}' is not an amount.")
            if up_to <= previous:
                raise RuleError("Amounts must go up from one line to the next.")
            previous = up_to
        band = {"up_to": None if up_to is None else str(up_to)}
        if rule.startswith("any"):
            try:
                band["any"] = int(rule[3:].strip() or "1")
            except ValueError:
                raise RuleError(f"Line {i + 1}: write 'any 1', 'any 2', ...")
            if band["any"] < 1:
                raise RuleError(f"Line {i + 1}: at least one signature.")
        else:
            groups = {}
            for part in rule.replace(" ", "").split("+"):
                if len(part) < 2 or not part[0].isalpha() or not part[1:].isdigit() or int(part[1:]) < 1:
                    raise RuleError(f"Line {i + 1}: write groups as A1 + B1.")
                groups[part[0].upper()] = groups.get(part[0].upper(), 0) + int(part[1:])
            band["groups"] = groups
        bands.append(band)
    if bands[-1]["up_to"] is not None:
        raise RuleError("End with an 'above: ...' line so every amount is covered.")
    return bands


def band_for(bands: list[dict], amount: Decimal) -> dict:
    for b in bands:
        if b["up_to"] is None or amount <= Decimal(b["up_to"]):
            return b
    return bands[-1]


def describe(band: dict) -> str:
    if "any" in band:
        return f"any {band['any']} signator{'y' if band['any'] == 1 else 'ies'}"
    return " + ".join(f"{n} of group {g}" for g, n in sorted(band["groups"].items()))


def satisfied(band: dict, groups_signed: list[str]) -> bool:
    if "any" in band:
        return len(groups_signed) >= band["any"]
    return all(groups_signed.count(g) >= n for g, n in band["groups"].items())


def single_signature(band: dict, group: str) -> bool:
    """Can one person of `group` sign alone in this band?"""
    if "any" in band:
        return band["any"] == 1
    return sum(band["groups"].values()) == 1 and band["groups"].get(group) == 1
