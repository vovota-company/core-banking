from django.urls import path

from . import views

app_name = "vault"

urlpatterns = [
    path("", views.home, name="home"),
    path("return/", views.return_cash, name="return"),
    path("movements/<str:reference>/confirm/", views.confirm_movement, name="confirm"),
    path("counts/<str:reference>/verify/", views.verify_count, name="verify_count"),
]
