from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.payment_list, name="list"),
    path("new/", views.new_outgoing, name="new"),
    path("import/", views.import_incoming, name="import"),
    path("outbox/", views.outbox, name="outbox"),
    path("translate/", views.translate, name="translate"),
    path("<str:reference>/", views.payment_detail, name="detail"),
    path("<str:reference>/xml/", views.download_xml, name="xml"),
    path("<str:reference>/readable.pdf", views.download_readable, name="pdf"),
    path("<str:reference>/credit/", views.request_credit, name="credit"),
    path("<str:reference>/transmitted/", views.mark_transmitted, name="transmitted"),
]
