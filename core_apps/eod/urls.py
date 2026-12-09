from django.urls import path

from . import views

app_name = "eod"

urlpatterns = [
    path("", views.home, name="home"),
    path("<str:day>/", views.detail, name="detail"),
]
