from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView


def health(_request):
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("admin/", admin.site.urls),
    path("health/", health, name="health"),
    path("staff/", include("core_apps.portal.urls")),
    path("staff/approvals/", include("core_apps.approvals.urls")),
    path("staff/customers/", include("core_apps.customers.urls")),
    path("staff/aml/", include("core_apps.aml.urls")),
    path("staff/ledger/", include("core_apps.ledger.urls")),
    path("staff/payments/", include("core_apps.payments.urls")),
    path("staff/vault/", include("core_apps.vault.urls")),
    path("staff/mandates/", include("core_apps.mandates.urls")),
    path("staff/reports/regulatory/", include("core_apps.regreport.urls")),
    path("staff/risk/", include("core_apps.risk.urls")),
    path("staff/lending/", include("core_apps.lending.urls")),
    path("staff/treasury/", include("core_apps.treasury.urls")),
    path("staff/eod/", include("core_apps.eod.urls")),
    path("api/v1/fx/", include("core_apps.treasury.api_urls")),
    path("api/v1/loans/", include("core_apps.lending.api_urls")),
    path("teller/", include("core_apps.teller.teller_urls")),
    path("api/v1/auth/", include("core_apps.users.urls")),
    path("api/v1/accounts/", include("core_apps.accounts.urls")),
    path("api/v1/transactions/", include("core_apps.transactions.urls")),
    path("api/v1/cards/", include("core_apps.cards.urls")),
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/schema/swagger-ui/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/v1/schema/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]
