from core_apps.approvals.registry import register

from . import services

register("fx_conversion", "Large currency exchange", "fx.approve", services.execute_conversion, "transfer",
         on_not_executed=services.deal_not_executed)
register("fx_interbank", "Interbank FX deal", "treasury.approve", services.execute_interbank, "transfer",
         on_not_executed=services.deal_not_executed)
register("fx_rate", "Exchange rate outside the daily move limit", "treasury.approve", services.execute_rate, "transfer")
