from django.urls import path

from . import views

app_name = "aml"

urlpatterns = [
    path("", views.alert_list, name="list"),
    path("<str:reference>/", views.alert_detail, name="detail"),
    path("<str:reference>/assign/", views.assign, name="assign"),
    path("<str:reference>/note/", views.note, name="note"),
    path("<str:reference>/escalate/", views.escalate, name="escalate"),
    path("<str:reference>/close/", views.close, name="close"),
    path("<str:reference>/decide/", views.decide, name="decide"),
]
