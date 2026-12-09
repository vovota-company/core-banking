from core_apps.approvals.registry import register

from . import services

register("regreport", "Regulatory return", "regreport.approve", services.execute, "file-text",
         on_not_executed=services.not_executed)
register("regreport_fiu", "FIU return (cash / suspicious transactions)", "aml.decide", services.execute, "file-text",
         on_not_executed=services.not_executed)
