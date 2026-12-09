from django.urls import path

from . import views

app_name = "regreport"

urlpatterns = [
    path("", views.index, name="index"),
    path("<str:reference>/", views.detail, name="detail"),
    path("<str:reference>/action/", views.action, name="action"),
    path("<str:reference>/download/<str:fmt>/", views.download, name="download"),
]
