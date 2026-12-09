from django.urls import path

from . import views

app_name = "risk"

urlpatterns = [
    path("", views.register, name="register"),
    path("new/", views.new, name="new"),
    path("events/new/", views.event_new, name="event_new"),
    path("events/<str:reference>/", views.event, name="event"),
    path("<str:reference>/", views.detail, name="detail"),
    path("<str:reference>/act/", views.act, name="act"),
]
