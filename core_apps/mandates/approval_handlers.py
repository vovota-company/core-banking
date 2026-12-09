from core_apps.approvals.registry import register

from . import services

register("mandate", "Account mandate (signatories)", "accounts.approve", services.execute, "users",
         on_not_executed=services.not_executed)
