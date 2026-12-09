from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, staff_user
from core_apps.teller.models import TillSession
from core_apps.users.models import Branch

from . import services
from .models import LossEvent, Risk, RiskAction, rating


def risk_data(owner, **kw):
    d = {"title": "Cash shortage at tills", "category": "operational", "department": "Branch operations",
         "description": "Tellers pay out more than recorded", "cause": "", "consequence": "", "owner": owner,
         "inherent_likelihood": 4, "inherent_impact": 4, "controls": "Daily till count, dual control",
         "residual_likelihood": 3, "residual_impact": 3, "next_review": timezone.localdate() + timedelta(days=90)}
    d.update(kw)
    return d


@override_settings(RISK_APPETITE_SCORE=9)
class RiskRegisterTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.risk_officer = staff_user("risk_officer", branch=self.branch)
        self.ceo = staff_user("ceo", branch=self.branch)
        self.manager = staff_user("branch_manager", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password=TEST_PASSWORD))

    def test_scoring_and_ratings(self):
        r = services.create(user=self.risk_officer, data=risk_data(self.manager))
        self.assertEqual((r.inherent_score, r.inherent_rating, r.residual_score, r.residual_rating),
                         (16, "critical", 9, "medium"))
        self.assertFalse(r.above_appetite)
        self.assertEqual([rating(s) for s in (4, 5, 10, 16)], ["low", "medium", "high", "critical"])
        self.assertEqual(r.assessments.count(), 1)
        with self.assertRaises(services.RiskError):  # residual above inherent
            services.create(user=self.risk_officer, data=risk_data(self.manager, inherent_likelihood=1,
                                                                   inherent_impact=1))

    def test_reassess_keeps_history_and_needs_reason(self):
        r = services.create(user=self.risk_officer, data=risk_data(self.manager))
        scores = {"inherent_likelihood": 4, "inherent_impact": 4, "residual_likelihood": 2, "residual_impact": 3}
        with self.assertRaises(services.RiskError):
            services.reassess(r, user=self.risk_officer, scores=scores, controls="x", next_review=r.next_review,
                              note="")
        r = services.reassess(r, user=self.risk_officer, scores=scores, controls="Counts twice a day",
                              next_review=r.next_review, note="Second count added")
        self.assertEqual(r.residual_score, 6)
        self.assertEqual(r.assessments.count(), 2)

    def test_acceptance_within_appetite_is_direct_above_needs_ceo(self):
        small = services.create(user=self.risk_officer, data=risk_data(self.manager))
        self.assertEqual(services.request_acceptance(small, user=self.risk_officer, reason="Cost of control").status,
                         Risk.Status.ACCEPTED)
        big = services.create(user=self.risk_officer, data=risk_data(self.manager, residual_likelihood=4,
                                                                     residual_impact=3))
        big = services.request_acceptance(big, user=self.risk_officer, reason="Market conditions")
        self.assertEqual(big.status, Risk.Status.ACCEPTANCE_PENDING)
        req = ApprovalRequest.objects.get(reference=big.approval_reference)
        with self.assertRaises(Exception):  # the risk officer cannot approve it
            approvals.decide(req.pk, self.risk_officer, approve=True)
        approvals.decide(req.pk, self.ceo, approve=False, comment="Mitigate first")
        big.refresh_from_db()
        self.assertEqual(big.status, Risk.Status.OPEN)
        big = services.request_acceptance(big, user=self.risk_officer, reason="Market conditions, reviewed")
        approvals.decide(ApprovalRequest.objects.get(reference=big.approval_reference).pk, self.ceo, approve=True)
        big.refresh_from_db()
        self.assertEqual(big.status, Risk.Status.ACCEPTED)

    def test_actions_and_closing(self):
        r = services.create(user=self.risk_officer, data=risk_data(self.manager))
        a = services.add_action(r, user=self.risk_officer, description="Install cash recycler", owner=self.manager,
                                due_date=timezone.localdate() - timedelta(days=1))
        r.refresh_from_db()
        self.assertEqual(r.status, Risk.Status.MITIGATING)
        self.assertTrue(a.overdue)
        with self.assertRaises(services.RiskError):
            services.close(r, user=self.risk_officer, reason="done")
        with self.assertRaises(services.RiskError):  # not the owner and no risk.manage
            services.complete_action(a, user=self.teller, note="x")
        services.complete_action(a, user=self.manager, note="Installed on 3 Dec")
        services.close(r, user=self.risk_officer, reason="Recycler removes the manual payout")
        r.refresh_from_db()
        self.assertEqual(r.status, Risk.Status.CLOSED)

    def test_loss_event_reported_by_staff_and_reviewed_by_someone_else(self):
        today = timezone.localdate()
        data = {"category": "fraud", "occurred_on": today, "discovered_on": today, "description": "Forged cheque",
                "gross_loss": Decimal("500000"), "recovered": Decimal("100000"), "currency": "BIF", "near_miss": False}
        with self.assertRaises(services.RiskError):
            services.report_event(user=self.manager, data={**data, "recovered": Decimal("600000")})
        e = services.report_event(user=self.manager, data=data)
        self.assertEqual(e.net_loss, Decimal("400000"))
        r = services.create(user=self.risk_officer, data=risk_data(self.manager, category="fraud"))
        services.review_event(e, user=self.risk_officer, risk=r, root_cause="No signature check", close_it=True)
        e.refresh_from_db()
        self.assertEqual((e.status, e.risk), (LossEvent.Status.CLOSED, r))
        own = services.report_event(user=self.risk_officer, data=data)
        with self.assertRaises(services.RiskError):
            services.review_event(own, user=self.risk_officer, risk=None, root_cause="x", close_it=False)

    def test_kris_read_the_system(self):
        TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={}, status="closed",
                                   closed_at=timezone.now(), variance={"BIF": "-5000"})
        r = services.create(user=self.risk_officer, data=risk_data(self.manager))
        services.add_action(r, user=self.risk_officer, description="x", owner=self.manager,
                            due_date=timezone.localdate() - timedelta(days=3))
        kris = {k["name"]: k for k in services.key_risk_indicators()}
        self.assertEqual(kris["Till sessions with a cash difference (30 days)"]["value"], 1)
        self.assertEqual(kris["Overdue risk actions"]["level"], "amber")

    def test_portal(self):
        self.login(self.risk_officer)
        res = self.client.post(reverse("risk:new"), {**risk_data(self.manager.pk), "owner": self.manager.pk})
        r = Risk.objects.get()
        self.assertRedirects(res, reverse("risk:detail", kwargs={"reference": r.reference}))
        page = self.client.get(reverse("risk:register"))
        self.assertContains(page, r.reference)
        self.assertContains(page, "Key risk indicators")
        self.client.post(reverse("risk:act", kwargs={"reference": r.reference}), {
            "action": "add_action", "description": "Train tellers", "owner": self.manager.pk,
            "due_date": timezone.localdate() + timedelta(days=30)})
        self.assertEqual(RiskAction.objects.count(), 1)
        self.assertContains(self.client.get(reverse("risk:detail", kwargs={"reference": r.reference})),
                            "Train tellers")
        # a branch manager reports an event but cannot see the register or change risks
        self.client.logout()
        self.login(self.manager)
        self.assertEqual(self.client.get(reverse("risk:register")).status_code, 403)
        self.assertEqual(self.client.post(reverse("risk:act", kwargs={"reference": r.reference}),
                                          {"action": "close", "reason": "x"}).status_code, 403)
        # ...but, as the owner of an action, opens the risk and finishes it
        self.assertContains(self.client.get(reverse("risk:event_new")), "Train tellers")
        self.assertEqual(self.client.get(reverse("risk:detail", kwargs={"reference": r.reference})).status_code, 200)
        self.client.post(reverse("risk:act", kwargs={"reference": r.reference}), {
            "action": "complete_action", "action_id": RiskAction.objects.get().pk, "note": "Training held"})
        self.assertEqual(RiskAction.objects.get().status, "done")
        other = services.create(user=self.risk_officer, data=risk_data(self.ceo, title="Other"))
        self.assertEqual(self.client.get(reverse("risk:detail", kwargs={"reference": other.reference})).status_code,
                         403)
        today = timezone.localdate()
        res = self.client.post(reverse("risk:event_new"), {
            "category": "operational", "occurred_on": today, "discovered_on": today, "description": "ATM jam",
            "gross_loss": "0", "recovered": "0", "currency": "BIF", "near_miss": "on"})
        e = LossEvent.objects.get()
        self.assertRedirects(res, reverse("risk:event", kwargs={"reference": e.reference}))
        # tellers have no access at all
        self.client.logout()
        self.login(self.teller)
        self.assertEqual(self.client.get(reverse("risk:event_new")).status_code, 403)
