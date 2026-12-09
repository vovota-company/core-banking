from core_apps.approvals.registry import register

from . import services

register("loan_approval", "Loan approval", "lending.approve", services.execute_approval, "landmark",
         on_not_executed=services.approval_not_executed)
register("loan_approval_large", "Loan approval (large amount)", "lending.approve_large", services.execute_approval,
         "landmark", on_not_executed=services.approval_not_executed)
register("loan_disbursement", "Loan disbursement", "lending.disburse", services.execute_disbursement, "arrow-down",
         on_not_executed=services.disbursement_not_executed)
register("loan_write_off", "Loan write-off", "lending.approve_large", services.execute_write_off, "x",
         on_not_executed=services.write_off_not_executed)
