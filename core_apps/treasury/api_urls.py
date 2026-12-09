from django.urls import path

from . import api

urlpatterns = [
    path("rates/", api.RatesView.as_view(), name="fx-rates"),
    path("quote/", api.QuoteView.as_view(), name="fx-quote"),
    path("convert/", api.ConvertView.as_view(), name="fx-convert"),
]
