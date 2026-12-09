"""ISO 20022 messages used on SWIFT (CBPR+): build, read and translate into plain language.

`from core_apps.payments import iso20022 as iso` gives the pacs.008 API at the top level (iso.parse,
iso.build, iso.translate) plus `iso.read_any()` / `iso.translate_any()` for any supported message.
"""

from . import cancellation, notice, pacs002, pacs004, pacs008, pacs009, statements
from .common import (BIC_RE, CCY_RE, DESCRIPTIONS, IBAN_RE, SWIFT_TEXT_RE, Detected, IsoError, Party, detect,
                     is_bic, is_iban, load, normalise_iban)
from .pacs008 import (CHARGE_BEARERS, NAMESPACE, NS_PREFIX, SETTLEMENT_METHODS, VERSION, CreditTransfer, Pacs008,
                      Pacs008Error, build, parse, translate)

MODULES = {"pacs.008": pacs008, "pacs.002": pacs002, "pacs.004": pacs004, "pacs.009": pacs009,
           "camt.056": cancellation.camt056, "camt.029": cancellation.camt029,
           "camt.052": statements, "camt.053": statements, "camt.054": statements, "camt.057": notice}


def read_any(data):
    """(Detected, parsed message) for any supported message type."""
    d = detect(data)
    module = MODULES.get(d.name)
    if module is None:
        raise IsoError(f"{d.name} ({DESCRIPTIONS.get(d.name, '')}) is recognised but not handled yet.")
    return d, module.parse(data, detected=d)


def translate_any(data) -> tuple[str, list]:
    d, msg = read_any(data)
    return d.message_definition, MODULES[d.name].translate(msg)
