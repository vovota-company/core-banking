"""CSV and XML files of a frozen report, exactly as generated."""

import csv
import io
from xml.etree import ElementTree as ET

from django.conf import settings


def to_csv(report) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([settings.BANK_NAME if hasattr(settings, "BANK_NAME") else "Bank", report.get_kind_display()])
    w.writerow(["Reference", report.reference, "Period", report.period_start, report.period_end,
                "Base currency", report.base_currency, "Status", report.get_status_display()])
    w.writerow([])
    for label, value in report.data.get("summary", []):
        w.writerow([label, value])
    for section in report.data.get("sections", []):
        w.writerow([])
        w.writerow([section["heading"]])
        w.writerow(section["columns"])
        w.writerows(section["rows"])
    for warning in report.data.get("warnings", []):
        w.writerow(["Warning", warning])
    return buf.getvalue()


def _tag(text: str) -> str:
    t = "".join(c if c.isalnum() else "_" for c in text).strip("_")
    return ("C_" + t) if not t or t[0].isdigit() else t


def to_xml(report) -> bytes:
    root = ET.Element("RegulatoryReturn", {
        "reference": report.reference, "kind": report.kind, "periodStart": report.period_start.isoformat(),
        "periodEnd": report.period_end.isoformat(), "baseCurrency": report.base_currency,
        "reportingInstitutionBIC": getattr(settings, "BANK_BIC", ""), "status": report.status,
        "generatedAt": report.data.get("generated_at", "")})
    summary = ET.SubElement(root, "Summary")
    for label, value in report.data.get("summary", []):
        ET.SubElement(summary, "Item", {"label": label}).text = value
    for section in report.data.get("sections", []):
        s = ET.SubElement(root, "Section", {"heading": section["heading"]})
        tags = [_tag(c) for c in section["columns"]]
        for row in section["rows"]:
            r = ET.SubElement(s, "Row")
            for tag, value in zip(tags, row):
                ET.SubElement(r, tag).text = value
    if report.data.get("rates"):
        rates = ET.SubElement(root, "RatesUsed")
        for cur, mid in report.data["rates"]:
            ET.SubElement(rates, "Rate", {"currency": cur}).text = mid
    for warning in report.data.get("warnings", []):
        ET.SubElement(root, "Warning").text = warning
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
