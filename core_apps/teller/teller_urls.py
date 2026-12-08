from django.urls import path

from . import teller_views as views

app_name = "teller"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    # till
    path("till/", views.till, name="till"),
    path("till/review/", views.till_review, name="till_review"),
    # customers & accounts
    path("accounts/", views.account_search, name="search"),
    path("accounts/<uuid:account_id>/", views.account_detail, name="account"),
    path("accounts/<uuid:account_id>/statement/", views.account_statement, name="statement"),
    # counter operations
    path("cash/deposit/", views.cash_deposit, name="deposit"),
    path("cash/withdraw/", views.cash_withdraw, name="withdraw"),
    path("transfer/", views.transfer, name="transfer"),
    # audit & tracing
    path("receipt/<str:reference>/", views.receipt, name="receipt"),
    path("trace/", views.trace, name="trace"),
    path("journal/", views.journal, name="journal"),
]
