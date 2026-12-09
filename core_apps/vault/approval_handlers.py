from core_apps.approvals.registry import register

from .services import execute_external, external_not_executed

register("vault_cash", "Cash into / out of the branch vault", "vault.approve", execute_external, "landmark",
         on_not_executed=external_not_executed)
