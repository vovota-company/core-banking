from django.urls import path

from . import views

app_name = "treasury"

urlpatterns = [
    path("", views.home, name="home"),
    path("convert/", views.convert, name="convert"),
    path("interbank/", views.interbank, name="interbank"),
    path("deals/", views.deals, name="deals"),
]
