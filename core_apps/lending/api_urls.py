from django.urls import path

from . import api

urlpatterns = [
    path("", api.MyLoansView.as_view(), name="loan-list"),
    path("<str:reference>/", api.MyLoanDetailView.as_view(), name="loan-detail"),
]
