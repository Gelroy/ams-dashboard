"""Ticket emails — who is told, what the email may say, and when.

  1. Tenants     only people at the ticket's own customer are ever told.
  2. Content     an email never carries what a ticket says.
  3. Internal    internal notes and internal files are never announced.
  4. Trail       staff see who was told; customers never see the trail.
  5. Behaviour   who is told for each kind of change, the quiet period,
                 log / ses modes, and that a failure never breaks a
                 ticket action.

Services announce a change only once it is committed, so every test that
expects an email runs the on-commit callbacks through ``told``.
"""
# ruff: noqa: F811 — pytest fixtures imported from portal.tests

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from portal.models import PortalAccountStatus
from portal.outbound import HELD_BACK, held_back
from portal.tests import (  # noqa: F401 — fake_jwks and tenants are fixtures
    client,
    fake_jwks,
    make_account,
    make_user,
    portal_token,
    staff_token,
    tenants,
)
from staff.models import Staff
from support import notifications, services
from support.models import Ticket, TicketNotification

pytestmark = pytest.mark.django_db

P = "/api/portal/tickets"
S = "/api/support-tickets/"
STAFF = services.Actor("staff", "Tess Tech", "tech@imt.ca")
SECRET = "ZEBRA-CONFIDENTIAL"  # appears in every subject, message and file name


def cust(account) -> services.Actor:
    return services.Actor("customer", "User 1", account.email_lower, account)


def pdf(name=f"{SECRET}.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4 x", content_type="application/octet-stream")


@pytest.fixture(autouse=True)
def setup(settings, tmp_path):
    settings.REPORTS_BUCKET = ""
    settings.REPORTS_LOCAL_DIR = tmp_path / "files"
    settings.PORTAL_EMAIL_MODE = "log"
    settings.SUPPORT_NOTIFY_EMAILS = ["support@imt.ca"]


@pytest.fixture
def told(django_capture_on_commit_callbacks):
    """Run a ticket action and return the emails it caused."""

    def run(action):
        before = set(TicketNotification.objects.values_list("id", flat=True))
        with django_capture_on_commit_callbacks(execute=True):
            action()
        return list(TicketNotification.objects.exclude(id__in=before))

    return run


@pytest.fixture
def outbox(settings, monkeypatch):
    """Switch to real sending, into a list. The hosts are only set here:
    with PORTAL_HOST set, the test client's host stops serving the portal."""
    settings.PORTAL_HOST = "portal.test"
    settings.DASHBOARD_HOST = "dash.test"
    settings.PORTAL_EMAIL_MODE = "ses"
    settings.PORTAL_EMAIL_FROM = "support@ams.example.com"
    sent = []

    class FakeSes:
        def send_email(self, **kw):
            sent.append(kw)

    monkeypatch.setattr(notifications.boto3, "client", lambda name, **kw: FakeSes())
    return sent


def open_as(account, **kw):
    return services.open_ticket(
        account.org_user.organization,
        cust(account),
        subject=kw.get("subject", f"{SECRET} printer"),
        description=f"{SECRET} details",
    )


def emails(rows):
    return sorted(n.email for n in rows)


# ── 1. Tenants ─────────────────────────────────────────────────────────


def test_a_reply_is_announced_only_to_the_tickets_own_customer(tenants, told):
    ticket = open_as(tenants["acct_a"])
    rows = told(lambda: services.add_comment(ticket, STAFF, body="On it"))
    assert emails(rows) == ["ann@alpha.example.com"]
    assert rows[0].audience == "customer" and rows[0].reason == "reply"
    assert rows[0].portal_account_id == tenants["acct_a"].id
    assert not TicketNotification.objects.filter(email__contains="bravo").exists()


def test_someone_from_another_customer_on_the_thread_is_never_told(tenants, told):
    """Cannot happen through the API (portal views scope by organization);
    the recipient rule must hold even if such a row existed."""
    ticket = open_as(tenants["acct_a"])
    services.add_comment(ticket, cust(tenants["acct_b"]), body="planted")
    rows = told(lambda: services.add_comment(ticket, STAFF, body="Reply"))
    assert emails(rows) == ["ann@alpha.example.com"]


def test_a_ticket_opened_by_support_is_announced_to_that_customer_only(tenants, told):
    make_account(make_user(tenants["org_a"], 2, "carl@alpha.example.com"))
    rows = told(
        lambda: services.open_ticket(tenants["org_a"], STAFF, subject="Patch", description="x")
    )
    assert emails(rows) == ["ann@alpha.example.com", "carl@alpha.example.com"]
    assert {n.reason for n in rows} == {"opened"}


@pytest.mark.parametrize("how", ["disabled", "invited", "user_removed", "customer_removed"])
def test_people_who_cannot_sign_in_are_not_emailed(tenants, told, how):
    ticket = open_as(tenants["acct_a"])
    account, user = tenants["acct_a"], tenants["user_a"]
    if how == "disabled":
        account.status = PortalAccountStatus.DISABLED
        account.save()
    elif how == "invited":
        account.status = PortalAccountStatus.INVITED
        account.save()
    elif how == "user_removed":
        user.deleted_at = timezone.now()
        user.save()
    else:
        tenants["org_a"].deleted_at = timezone.now()
        tenants["org_a"].save()
    assert told(lambda: services.add_comment(ticket, STAFF, body="Hello?")) == []


# ── 2. Content ─────────────────────────────────────────────────────────


def test_no_email_carries_anything_the_ticket_says(tenants, told, outbox):
    ticket = open_as(tenants["acct_a"])
    told(lambda: services.add_comment(ticket, STAFF, body=f"{SECRET} reply", status="pending"))
    told(lambda: services.add_attachment(ticket, STAFF, pdf()))
    told(lambda: services.update_ticket(ticket, STAFF, status="resolved"))
    told(lambda: services.add_comment(ticket, cust(tenants["acct_a"]), body=f"{SECRET} again"))
    told(lambda: services.open_ticket(tenants["org_a"], STAFF, subject=SECRET, description=SECRET))
    told(lambda: open_as(tenants["acct_a"]))
    assert len(outbox) >= 5
    for message in outbox:
        text = repr(message)
        assert SECRET not in text and "Tess" not in text and "tech@imt.ca" not in text
    to_customer = [
        m for m in outbox if m["Destination"]["ToAddresses"] == ["ann@alpha.example.com"]
    ]
    body = to_customer[0]["Content"]["Simple"]["Body"]["Text"]["Data"]
    assert f"https://portal.test/tickets/{ticket.id}" in body and ticket.key in body
    assert "Waiting for your reply" in body  # the customer's wording, not the staff's
    # A customer is never sent the dashboard address, nor staff the portal's.
    assert not any("dash.test" in repr(m) for m in to_customer)


def test_the_staff_email_links_to_the_dashboard(tenants, told, outbox):
    rows = told(lambda: open_as(tenants["acct_a"]))
    (message,) = outbox
    assert message["Destination"]["ToAddresses"] == ["support@imt.ca"]
    assert message["FromEmailAddress"] == "support@ams.example.com"
    body = message["Content"]["Simple"]["Body"]["Text"]["Data"]
    assert f"https://dash.test/tickets/{rows[0].ticket_id}" in body
    assert "Alpha Health" in message["Content"]["Simple"]["Subject"]["Data"]
    assert "portal.test" not in body and rows[0].status == "sent"


# ── 3. Internal ────────────────────────────────────────────────────────


def test_internal_notes_and_internal_files_are_never_announced(tenants, told):
    ticket = open_as(tenants["acct_a"])
    assert told(lambda: services.add_comment(ticket, STAFF, body="note", internal=True)) == []
    assert told(lambda: services.add_attachment(ticket, STAFF, pdf(), internal=True)) == []


# ── 4. Trail ───────────────────────────────────────────────────────────


def test_staff_see_the_email_trail_and_customers_never_do(tenants, told):
    colleague = make_account(make_user(tenants["org_a"], 2, "carl@alpha.example.com"))
    ticket = open_as(tenants["acct_a"])
    services.add_comment(ticket, cust(colleague), body="me too")
    told(lambda: services.add_comment(ticket, STAFF, body="Looking"))
    trail = client(staff_token()).get(f"{S}{ticket.id}/").json()["notifications"]
    assert sorted(n["email"] for n in trail if n["audience"] == "customer") == [
        "ann@alpha.example.com",
        "carl@alpha.example.com",
    ]
    assert {n["status"] for n in trail} == {"logged"}
    r = client(portal_token(tenants["acct_a"])).get(f"{P}/{ticket.id}")
    assert r.status_code == 200 and "notifications" not in r.json()
    text = r.content.decode()
    assert "carl@alpha.example.com" not in text and "support@imt.ca" not in text


# ── 5. Behaviour ───────────────────────────────────────────────────────


def test_a_new_customer_ticket_goes_to_the_support_mailbox(tenants, told, settings):
    settings.SUPPORT_NOTIFY_EMAILS = ["support@imt.ca", "oncall@imt.ca"]
    rows = told(lambda: open_as(tenants["acct_a"]))
    assert emails(rows) == ["oncall@imt.ca", "support@imt.ca"]
    assert {(n.audience, n.reason, n.status) for n in rows} == {("staff", "opened", "logged")}


def test_without_a_support_mailbox_staff_are_not_emailed(tenants, told, settings):
    settings.SUPPORT_NOTIFY_EMAILS = []
    assert told(lambda: open_as(tenants["acct_a"])) == []


def test_a_customer_reply_goes_to_the_assignee_when_that_is_a_staff_address(tenants, told):
    ticket = open_as(tenants["acct_a"])
    Ticket.objects.filter(pk=ticket.pk).update(assignee_email="tech@imt.ca", staff_unread=False)
    rows = told(lambda: services.add_comment(ticket, cust(tenants["acct_a"]), body="Any news?"))
    assert emails(rows) == ["tech@imt.ca"]
    # A new ticket still goes to the mailbox: nobody is assigned yet.
    assert emails(told(lambda: open_as(tenants["acct_a"]))) == ["support@imt.ca"]


def test_an_assignee_outside_the_company_is_not_emailed(tenants, told):
    ticket = open_as(tenants["acct_a"])
    Ticket.objects.filter(pk=ticket.pk).update(
        assignee_email="someone@elsewhere.example.net", staff_unread=False
    )
    rows = told(lambda: services.add_comment(ticket, cust(tenants["acct_a"]), body="Hello"))
    assert emails(rows) == ["support@imt.ca"]
    # Known to the dashboard as staff: then it is a staff address.
    Staff.objects.create(name="Contractor", email="someone@elsewhere.example.net")
    Ticket.objects.filter(pk=ticket.pk).update(staff_unread=False)
    rows = told(lambda: services.add_comment(ticket, cust(tenants["acct_a"]), body="Hello?"))
    assert emails(rows) == ["someone@elsewhere.example.net"]


def test_everyone_on_the_ticket_is_told_but_not_bystanders(tenants, told):
    carl = make_account(make_user(tenants["org_a"], 2, "carl@alpha.example.com"))
    make_account(make_user(tenants["org_a"], 3, "dee@alpha.example.com"))  # never on the ticket
    ticket = open_as(tenants["acct_a"])
    services.add_comment(ticket, cust(carl), body="Same here")
    rows = told(lambda: services.add_comment(ticket, STAFF, body="Fixed"))
    assert emails(rows) == ["ann@alpha.example.com", "carl@alpha.example.com"]


def test_a_burst_of_replies_and_files_is_one_email(tenants, told):
    ticket = open_as(tenants["acct_a"])
    assert len(told(lambda: services.add_comment(ticket, STAFF, body="First"))) == 1
    assert told(lambda: services.add_comment(ticket, STAFF, body="And another thing")) == []
    assert told(lambda: services.add_attachment(ticket, STAFF, pdf())) == []
    # A status change is always announced.
    rows = told(lambda: services.update_ticket(ticket, STAFF, status="resolved"))
    assert [n.reason for n in rows] == ["status"]


def test_once_the_customer_has_looked_the_next_reply_is_announced(tenants, told):
    ticket = open_as(tenants["acct_a"])
    told(lambda: services.add_comment(ticket, STAFF, body="First"))
    assert client(portal_token(tenants["acct_a"])).get(f"{P}/{ticket.id}").status_code == 200
    assert len(told(lambda: services.add_comment(ticket, STAFF, body="Second"))) == 1


def test_after_the_quiet_period_an_unread_ticket_is_announced_again(tenants, told):
    ticket = open_as(tenants["acct_a"])
    told(lambda: services.add_comment(ticket, STAFF, body="First"))
    TicketNotification.objects.update(created_at=timezone.now() - timedelta(minutes=16))
    assert len(told(lambda: services.add_comment(ticket, STAFF, body="Reminder"))) == 1


def test_files_added_while_opening_a_ticket_do_not_repeat_the_new_ticket_email(tenants, told):
    ann = tenants["acct_a"]
    holder = {}
    assert len(told(lambda: holder.update(t=open_as(ann)))) == 1
    assert told(lambda: services.add_attachment(holder["t"], cust(ann), pdf())) == []


def test_a_customer_resolving_or_a_priority_change_sends_nothing(tenants, told):
    ticket = open_as(tenants["acct_a"])
    assert told(lambda: services.update_ticket(ticket, STAFF, priority="urgent")) == []
    assert told(lambda: services.resolve_by_customer(ticket, cust(tenants["acct_a"]))) == []


def test_nothing_is_announced_when_the_change_is_rolled_back(tenants, told, outbox):
    """Checked against what was actually sent: a record written inside
    the failed transaction would vanish with it, the email would not."""
    ticket = open_as(tenants["acct_a"])

    def failing():
        try:
            with transaction.atomic():
                services.add_comment(ticket, STAFF, body="Never happened")
                raise RuntimeError("boom")
        except RuntimeError:
            pass

    assert told(failing) == []
    assert outbox == [] and ticket.comments.count() == 0


def test_a_failed_send_is_recorded_and_the_reply_still_lands(tenants, told, settings, monkeypatch):
    settings.PORTAL_EMAIL_MODE = "ses"
    settings.PORTAL_EMAIL_FROM = "support@ams.example.com"

    class Broken:
        def send_email(self, **kw):
            raise RuntimeError("SES says no")

    monkeypatch.setattr(notifications.boto3, "client", lambda name, **kw: Broken())
    ticket = open_as(tenants["acct_a"])
    r = {}
    rows = told(
        lambda: r.update(
            resp=client(staff_token()).post(
                f"{S}{ticket.id}/comments/", {"body": "Reply"}, format="json"
            )
        )
    )
    assert r["resp"].status_code == 201
    assert [(n.status, n.detail) for n in rows] == [("failed", "SES says no")]
    # A failed attempt does not count as having told them.
    Ticket.objects.filter(pk=ticket.pk).update(customer_unread=True)
    assert len(told(lambda: services.add_comment(ticket, STAFF, body="Again"))) == 1


def test_an_allow_list_is_the_only_place_email_goes(tenants, told, outbox, settings):
    """Dev has made-up customers: only listed addresses are really sent to."""
    settings.PORTAL_EMAIL_ALLOW = ["support@imt.ca"]
    r = {}
    opened = told(lambda: r.update(t=open_as(tenants["acct_a"])))
    assert [(n.email, n.status) for n in opened] == [("support@imt.ca", "sent")]
    replied = told(lambda: services.add_comment(r["t"], STAFF, body="Reply"))
    assert [(n.email, n.status, n.detail) for n in replied] == [
        ("ann@alpha.example.com", "logged", HELD_BACK)
    ]
    assert [m["Destination"]["ToAddresses"] for m in outbox] == [["support@imt.ca"]]


def test_the_allow_list_ignores_case_and_is_off_when_empty(settings):
    settings.PORTAL_EMAIL_ALLOW = ["me@home.example.com"]
    assert held_back(" Me@Home.example.com ") == ""
    assert held_back("you@home.example.com") == HELD_BACK
    settings.PORTAL_EMAIL_ALLOW = []
    assert held_back("anyone@anywhere.example.com") == ""


def test_a_crash_while_notifying_never_breaks_the_ticket_action(tenants, told, monkeypatch):
    def explode(*a, **kw):
        raise RuntimeError("recipient lookup broke")

    monkeypatch.setattr(notifications, "customer_recipients", explode)
    ticket = open_as(tenants["acct_a"])
    r = {}
    rows = told(
        lambda: r.update(
            resp=client(staff_token()).post(
                f"{S}{ticket.id}/comments/", {"body": "Reply"}, format="json"
            )
        )
    )
    assert r["resp"].status_code == 201 and rows == []
    assert ticket.comments.filter(body="Reply").exists()


def test_through_the_api_a_reply_with_a_status_is_one_email(tenants, told):
    ticket = open_as(tenants["acct_a"])
    rows = told(
        lambda: client(staff_token()).post(
            f"{S}{ticket.id}/comments/", {"body": "Done", "status": "resolved"}, format="json"
        )
    )
    assert [(n.email, n.reason) for n in rows] == [("ann@alpha.example.com", "reply")]
    rows = told(
        lambda: client(portal_token(tenants["acct_a"])).post(
            f"{P}/{ticket.id}/comments", {"body": "Not fixed"}, format="json"
        )
    )
    assert [(n.email, n.audience) for n in rows] == [("support@imt.ca", "staff")]


def test_the_settings_default_to_no_staff_mailbox():
    from ams_dashboard import settings as real

    assert real.SUPPORT_NOTIFY_EMAILS == [] and real.DASHBOARD_HOST == ""
