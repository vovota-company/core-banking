from django.urls import path

from . import views

app_name = "lending"

urlpatterns = [
    path("", views.loan_list, name="list"),
    path("new/", views.new_application, name="new"),
    path("portfolio/", views.portfolio, name="portfolio"),
    path("products/", views.products, name="products"),
    path("<str:reference>/", views.detail, name="detail"),
    path("<str:reference>/disburse/", views.request_disbursement, name="disburse"),
    path("<str:reference>/collect/", views.collect, name="collect"),
    path("<str:reference>/prepay/", views.prepay, name="prepay"),
    path("<str:reference>/write-off/", views.write_off, name="write_off"),
]
