from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .models import Transaction


def signed_amount(txn: Transaction, account):
    if txn.transaction_type in (Transaction.Type.DEPOSIT, Transaction.Type.PAYMENT_IN):
        return txn.amount
    if txn.transaction_type in (Transaction.Type.WITHDRAWAL, Transaction.Type.PAYMENT_OUT):
        return -txn.amount
    return -txn.amount if txn.account_id == account.pk else txn.amount


def build_statement_pdf(account, transactions, date_from=None, date_to=None) -> bytes:
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
        title=f"Statement {account.account_number}",
    )
    styles = getSampleStyleSheet()
    period = f"{date_from or 'beginning'} to {date_to or 'today'}"
    story = [
        Paragraph("Account Statement", styles["Title"]),
        Paragraph(f"Account: <b>{account.account_number}</b> ({account.get_account_type_display()}, {account.currency})",
                  styles["Normal"]),
        Paragraph(f"Holder: {account.customer.full_name or account.customer.email}", styles["Normal"]),
        Paragraph(f"Period: {period}", styles["Normal"]),
        Paragraph(f"Generated: {timezone.now():%Y-%m-%d %H:%M UTC}", styles["Normal"]),
        Paragraph(f"Current balance: <b>{account.balance} {account.currency}</b>", styles["Normal"]),
        Spacer(1, 8 * mm),
    ]

    rows = [["Date", "Reference", "Type", "Description", "Amount"]]
    credits = debits = 0
    for txn in transactions:
        amount = signed_amount(txn, account)
        credits += amount if amount > 0 else 0
        debits += -amount if amount < 0 else 0
        rows.append([
            f"{txn.created_at:%Y-%m-%d %H:%M}",
            txn.reference,
            txn.get_transaction_type_display(),
            Paragraph((txn.description or "-")[:80], styles["BodyText"]),
            f"{amount:+,.2f}",
        ])
    if len(rows) == 1:
        rows.append(["", "No transactions in this period", "", "", ""])

    table = Table(rows, repeatRows=1, colWidths=[32 * mm, 40 * mm, 24 * mm, 56 * mm, 28 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3a5f")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("ALIGN", (-1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f5f9")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c8d0da")),
    ]))
    story += [
        table,
        Spacer(1, 6 * mm),
        Paragraph(f"Total credits: {credits:,.2f} {account.currency} &nbsp;&nbsp; "
                  f"Total debits: {debits:,.2f} {account.currency}", styles["Normal"]),
    ]
    doc.build(story)
    return buffer.getvalue()
