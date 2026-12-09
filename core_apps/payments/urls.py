from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.payment_list, name="list"),
    path("new/", views.new_outgoing, name="new"),
    path("bank-transfer/", views.new_bank_transfer, name="bank_transfer"),
    path("correspondents/", views.correspondents, name="correspondents"),
    path("notice-to-receive/", views.notice_to_receive, name="notice"),
    path("vostro-statement/", views.vostro_statement, name="vostro_statement"),
    path("screening/", views.screening_queue, name="screening"),
    path("sanctions/", views.sanctions_list, name="sanctions"),
    path("correspondents/<uuid:pk>/reconcile/", views.reconcile, name="reconcile"),
    path("import/", views.import_incoming, name="import"),
    path("outbox/", views.outbox, name="outbox"),
    path("translate/", views.translate, name="translate"),
    path("messages/", views.message_list, name="messages"),
    path("messages/<str:reference>/", views.message_detail, name="message"),
    path("messages/<str:reference>/xml/", views.message_xml, name="message_xml"),
    path("messages/<str:reference>/transmitted/", views.message_transmitted, name="message_transmitted"),
    path("<str:reference>/", views.payment_detail, name="detail"),
    path("<str:reference>/xml/", views.download_xml, name="xml"),
    path("<str:reference>/readable.pdf", views.download_readable, name="pdf"),
    path("<str:reference>/credit/", views.request_credit, name="credit"),
    path("<str:reference>/decline/", views.decline, name="decline"),
    path("<str:reference>/refund/", views.refund, name="refund"),
    path("<str:reference>/return/", views.return_payment, name="return"),
    path("<str:reference>/recall/", views.recall, name="recall"),
    path("<str:reference>/refuse-recall/", views.refuse_recall, name="refuse_recall"),
    path("<str:reference>/transmitted/", views.mark_transmitted, name="transmitted"),
]
