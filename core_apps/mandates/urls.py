from django.urls import path

from . import views

app_name = "mandates"

urlpatterns = [
    path("", views.index, name="index"),
    path("accounts/<uuid:pk>/", views.account, name="account"),
    path("signatures/<int:pk>/", views.signature, name="signature"),
]
