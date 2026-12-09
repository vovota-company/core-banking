from core_apps.approvals.registry import register

from . import services

register("risk_acceptance", "Accept a risk above appetite", "risk.approve", services.execute_acceptance, "shield-check",
         on_not_executed=services.acceptance_not_executed)
