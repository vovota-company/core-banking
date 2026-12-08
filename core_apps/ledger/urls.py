from django.urls import path

from . import views

app_name = "ledger"

urlpatterns = [
    path("", views.chart, name="chart"),
    path("journals/", views.journals, name="journals"),
    path("journals/new/", views.journal_new, name="journal_new"),
    path("journals/<str:reference>/", views.journal_detail, name="journal"),
    path("journals/<str:reference>/reverse/", views.journal_reverse, name="journal_reverse"),
    path("trial-balance/", views.trial_balance_view, name="trial_balance"),
]
