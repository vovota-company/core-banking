from core_apps.approvals.registry import register

from .services import execute_credit, execute_refund, execute_release, execute_return, on_not_executed

register("swift_release", "Release outgoing SWIFT payment (pacs.008)", "payments.approve", execute_release,
         "arrow-up", on_not_executed=on_not_executed)
register("swift_credit", "Credit incoming SWIFT payment (pacs.008)", "payments.approve", execute_credit,
         "arrow-down", on_not_executed=on_not_executed)
register("swift_refund", "Refund a SWIFT payment rejected by the receiving bank", "payments.approve",
         execute_refund, "arrow-down", on_not_executed=on_not_executed)
register("swift_return", "Return an incoming SWIFT payment to the sending bank (pacs.004)", "payments.approve",
         execute_return, "arrow-up", on_not_executed=on_not_executed)
