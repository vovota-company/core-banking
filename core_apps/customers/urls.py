from django.urls import path

from . import views

app_name = "customers"

urlpatterns = [
    path("", views.customer_list, name="list"),
    path("capture/", views.capture, name="capture"),
    path("kyc/", views.kyc_queue, name="kyc_queue"),
    path("kyc/<str:reference>/", views.kyc_detail, name="kyc_detail"),
    path("kyc/<str:reference>/review/", views.kyc_review, name="kyc_review"),
    path("kyc/<str:reference>/decide/", views.kyc_decide, name="kyc_decide"),
    path("kyc/<str:reference>/resubmit/", views.kyc_resubmit, name="kyc_resubmit"),
    path("kyc/<str:reference>/document/<str:kind>/", views.kyc_document, name="kyc_document"),
    path("<uuid:pk>/", views.customer_detail, name="detail"),
    path("<uuid:pk>/open-account/", views.account_open, name="account_open"),
    path("accounts/<uuid:pk>/status/", views.account_status, name="account_status"),
    path("accounts/<uuid:pk>/mobile/link/", views.mobile_link, name="mobile_link"),
    path("accounts/<uuid:pk>/mobile/unlink/", views.mobile_unlink, name="mobile_unlink"),
]
