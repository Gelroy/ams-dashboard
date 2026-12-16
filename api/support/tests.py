"""Support tickets and notices — isolation first, then the workflow.

Isolation (docs/CUSTOMER_PORTAL.md §4):

  1. Tenants        a customer sees only their own organization's tickets
                    and notices: by list, by id, and through every nested
                    route (comments, resolve, attachments).
  2. Internal       staff-only notes and their files never appear in any
                    customer response, and cannot be fetched by id.
  3. Identity       who wrote something comes from the token, never from
                    the request; a ticket is always filed under the
                    caller's own organization.
  4. Roles          customers cannot reach the staff queue; viewers cannot
                    change it; a delivery key opens none of it.

S3 is never contacted: files go to a temporary directory.
"""

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from portal.models import PortalAccountStatus
from portal.tests import (  # noqa: F401 — fake_jwks and tenants are fixtures
    client,
    fake_jwks,
    make_account,
    make_user,
    portal_token,
    staff_token,
    tenants,
)
from reports import storage
from support import services
from support.models import (
    Notice,
    Ticket,
    TicketAttachment,
    TicketComment,
    TicketCounter,
    TicketPriority,
    TicketStatus,
)

pytestmark = pytest.mark.django_db

P = "/api/portal/tickets"
S = "/api/support-tickets/"


@pytest.fixture(autouse=True)
def local_storage(settings, tmp_path):
    settings.REPORTS_BUCKET = ""
    settings.REPORTS_LOCAL_DIR = tmp_path / "files"


def staff(admin=True):
    return client(staff_token(admin=admin))


def customer(account):
    return client(portal_token(account))


STAFF = services.Actor("staff", "Tess Tech", "tech@imt.ca")


def cust(account) -> services.Actor:
    return services.Actor("customer", "User 1", account.email_lower, account)


def pdf(name="evidence.pdf", data=b"%PDF-1.4 evidence"):
    return SimpleUploadedFile(name, data, content_type="application/octet-stream")


@pytest.fixture
def desk(tenants):  # noqa: F811 — the imported fixture
    """One ticket per tenant, each with a public reply, an internal note,
    a public file and an internal file. Every value carries the tenant's
    marker so a leak in either direction is detectable."""
    out = dict(tenants)
    for letter, marker in (("a", "ALPHA"), ("b", "BRAVO")):
        org, account = tenants[f"org_{letter}"], tenants[f"acct_{letter}"]
        ticket = services.open_ticket(
            org, cust(account), subject=f"{marker} printer down", description=f"{marker} details"
        )
        services.add_comment(ticket, STAFF, body=f"{marker} public reply")
        services.add_comment(ticket, STAFF, body=f"{marker} SECRET note", internal=True)
        out[f"file_{letter}"] = services.add_attachment(
            ticket, cust(account), pdf(f"{marker}-public.pdf")
        )
        out[f"secret_file_{letter}"] = services.add_attachment(
            ticket, STAFF, pdf(f"{marker}-SECRET.pdf"), internal=True
        )
        out[f"ticket_{letter}"] = Ticket.objects.get(pk=ticket.pk)
    return out


# ── 1. Tenants ─────────────────────────────────────────────────────────


def test_customer_lists_only_their_own_tickets(desk):
    r = customer(desk["acct_a"]).get(P)
    assert r.status_code == 200
    assert [t["subject"] for t in r.json()] == ["ALPHA printer down"]
    assert "BRAVO" not in r.content.decode()


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("get", ""),
        ("post", "/comments"),
        ("post", "/resolve"),
        ("post", "/attachments"),
    ],
)
def test_another_customers_ticket_is_not_found_on_every_route(desk, method, suffix):
    c = customer(desk["acct_a"])
    url = f"{P}/{desk['ticket_b'].id}{suffix}"
    body = {"body": "let me in", "file": pdf()} if suffix == "/attachments" else {"body": "x"}
    r = getattr(c, method)(url, body, format="multipart" if suffix == "/attachments" else "json")
    assert r.status_code == 404
    theirs = Ticket.objects.get(pk=desk["ticket_b"].id)
    assert theirs.status == desk["ticket_b"].status
    assert theirs.comments.count() == 2 and theirs.attachments.count() == 2


def test_another_customers_file_is_not_downloadable(desk):
    c = customer(desk["acct_a"])
    theirs, mine = desk["file_b"], desk["ticket_a"]
    assert c.get(f"{P}/{theirs.ticket_id}/attachments/{theirs.id}").status_code == 404
    # Nor by pairing their file id with my own ticket.
    assert c.get(f"{P}/{mine.id}/attachments/{theirs.id}").status_code == 404
    ok = c.get(f"{P}/{mine.id}/attachments/{desk['file_a'].id}")
    assert ok.status_code == 200 and ok.content == b"%PDF-1.4 evidence"


def test_a_new_ticket_is_always_filed_under_the_callers_organization(desk):
    r = customer(desk["acct_a"]).post(
        P,
        {
            "subject": "Sneaky",
            "description": "trying to file under someone else",
            "organization": str(desk["org_b"].id),
            "organization_id": str(desk["org_b"].id),
            "opened_by_name": "Somebody Else",
            "opened_by_email": "boss@bravo.example.com",
            "status": "closed",
            "assignee_email": "tech@imt.ca",
        },
        format="json",
    )
    assert r.status_code == 201, r.json()
    ticket = Ticket.objects.get(pk=r.json()["id"])
    assert ticket.organization_id == desk["org_a"].id
    assert ticket.opened_by_email == "ann@alpha.example.com"
    assert ticket.opened_by_account_id == desk["acct_a"].id
    assert ticket.status == TicketStatus.OPEN and ticket.assignee_email == ""
    assert not customer(desk["acct_b"]).get(P).json()[1:]  # still just their own one


def test_colleagues_at_the_same_customer_share_tickets(desk):
    colleague = make_account(make_user(desk["org_a"], 2, "carl@alpha.example.com"))
    c = customer(colleague)
    (listed,) = c.get(P).json()
    assert listed["opened_by_me"] is False and listed["opened_by"] == "User 1"
    r = c.post(f"{P}/{desk['ticket_a'].id}/comments", {"body": "Same here"}, format="json")
    assert r.status_code == 201
    assert [m["is_me"] for m in r.json()["comments"] if m["kind"] == "comment"][-1] is True


def test_tickets_need_a_usable_customer_token(desk):
    url = f"{P}/{desk['ticket_a'].id}"
    assert client().get(P).status_code == 401
    assert staff().get(url).status_code == 401
    desk["acct_a"].status = PortalAccountStatus.DISABLED
    desk["acct_a"].save(update_fields=["status"])
    assert customer(desk["acct_a"]).get(url).status_code == 401
    assert customer(desk["acct_a"]).post(P, {"subject": "x", "description": "y"}).status_code == 401


def test_a_deleted_ticket_disappears_for_the_customer(desk):
    assert staff().delete(f"{S}{desk['ticket_a'].id}/").status_code == 204
    c = customer(desk["acct_a"])
    assert c.get(P).json() == []
    assert c.get(f"{P}/{desk['ticket_a'].id}").status_code == 404
    assert (
        c.get(f"{P}/{desk['ticket_a'].id}/attachments/{desk['file_a'].id}").status_code == 404
    )


def test_notices_reach_only_their_own_customer_and_only_while_in_force(desk):
    now = timezone.now()
    Notice.objects.create(organization=desk["org_a"], title="ALPHA maintenance", severity="warning")
    Notice.objects.create(organization=desk["org_b"], title="BRAVO maintenance")
    Notice.objects.create(
        organization=desk["org_a"], title="ALPHA expired", expires_at=now - timedelta(hours=1)
    )
    Notice.objects.create(
        organization=desk["org_a"], title="ALPHA future", published_at=now + timedelta(days=1)
    )
    Notice.objects.create(organization=desk["org_a"], title="ALPHA withdrawn", deleted_at=now)
    r = customer(desk["acct_a"]).get("/api/portal/notices")
    assert r.status_code == 200
    assert [n["title"] for n in r.json()] == ["ALPHA maintenance"]
    assert "created_by_email" not in r.json()[0]
    # Read-only for customers, and nothing addressable by id.
    c = customer(desk["acct_a"])
    assert c.post("/api/portal/notices", {"title": "x"}, format="json").status_code == 405
    other = Notice.objects.get(title="BRAVO maintenance")
    assert c.get(f"/api/portal/notices/{other.id}").status_code == 404


# ── 2. Internal notes ──────────────────────────────────────────────────


def test_internal_notes_and_files_never_reach_the_customer(desk):
    c = customer(desk["acct_a"])
    detail = c.get(f"{P}/{desk['ticket_a'].id}")
    text = detail.content.decode() + c.get(P).content.decode()
    assert "ALPHA public reply" in text and "ALPHA-public.pdf" in text
    assert "SECRET" not in text and "is_internal" not in text
    secret = desk["secret_file_a"]
    assert c.get(f"{P}/{secret.ticket_id}/attachments/{secret.id}").status_code == 404
    # Staff see both.
    full = staff().get(f"{S}{desk['ticket_a'].id}/").content.decode()
    assert "ALPHA SECRET note" in full and "ALPHA-SECRET.pdf" in full


def test_staff_identities_are_not_shown_to_customers(desk):
    services.update_ticket(desk["ticket_a"], STAFF, assignee_email="tech@imt.ca", status="pending")
    text = customer(desk["acct_a"]).get(f"{P}/{desk['ticket_a'].id}").content.decode()
    assert "AMS Support" in text
    assert "Tess Tech" not in text and "imt.ca" not in text and "assignee" not in text


def test_a_customer_cannot_post_an_internal_note_or_set_a_status(desk):
    r = customer(desk["acct_a"]).post(
        f"{P}/{desk['ticket_a'].id}/comments",
        {"body": "hello", "internal": True, "status": "closed", "author_type": "staff"},
        format="json",
    )
    assert r.status_code == 201
    comment = TicketComment.objects.filter(ticket=desk["ticket_a"], kind="comment").last()
    assert comment.is_internal is False and comment.author_type == "customer"
    assert comment.author_email == "ann@alpha.example.com"
    assert Ticket.objects.get(pk=desk["ticket_a"].id).status == TicketStatus.OPEN


def test_the_rules_hold_below_the_api_too(desk):
    """Even if a view passed them through, a customer's "internal" and
    "status" are ignored by the workflow itself."""
    me = cust(desk["acct_a"])
    comment = services.add_comment(
        desk["ticket_a"], me, body="hello", internal=True, status="closed"
    )
    assert comment.is_internal is False
    assert Ticket.objects.get(pk=desk["ticket_a"].id).status == TicketStatus.OPEN
    made = services.add_attachment(desk["ticket_a"], me, pdf(), internal=True)
    assert made.is_internal is False
    with pytest.raises(services.SupportError) as refused:
        services.update_ticket(desk["ticket_a"], me, status="closed")
    assert refused.value.status == 403


def test_an_internal_note_changes_nothing_the_customer_can_notice(desk):
    ticket = desk["ticket_a"]
    customer(desk["acct_a"]).get(f"{P}/{ticket.id}")  # customer has seen everything
    before = Ticket.objects.get(pk=ticket.id)
    r = staff().post(
        f"{S}{ticket.id}/comments/", {"body": "note to self", "internal": True}, format="json"
    )
    assert r.status_code == 201
    after = Ticket.objects.get(pk=ticket.id)
    assert after.customer_unread is False and after.status == before.status
    assert after.last_activity_at == before.last_activity_at
    listed = customer(desk["acct_a"]).get(P).json()[0]
    assert listed["has_update"] is False


# ── 3. Roles ───────────────────────────────────────────────────────────


def test_customer_tokens_cannot_use_the_staff_queue(desk):
    c = customer(desk["acct_a"])
    ticket = desk["ticket_a"]
    assert c.get(S).status_code == 401
    assert c.get(f"{S}{ticket.id}/").status_code == 401
    assert c.get(f"{S}summary/").status_code == 401
    assert c.patch(f"{S}{ticket.id}/", {"status": "closed"}, format="json").status_code == 401
    assert c.get(f"{S}{ticket.id}/attachments/{desk['secret_file_a'].id}/").status_code == 401
    assert c.get("/api/notices/").status_code == 401
    assert c.post("/api/notices/", {"title": "x"}, format="json").status_code == 401


def test_viewers_read_the_queue_but_cannot_change_it(desk):
    viewer = staff(admin=False)
    ticket = desk["ticket_a"]
    services.add_comment(ticket, cust(desk["acct_a"]), body="any news?")
    assert viewer.get(S).status_code == 200
    assert viewer.get(f"{S}{ticket.id}/").status_code == 200
    # A read-only look does not mark the ticket as seen.
    assert Ticket.objects.get(pk=ticket.id).staff_unread is True
    writes = [
        viewer.post(f"{S}{ticket.id}/comments/", {"body": "x"}, format="json"),
        viewer.patch(f"{S}{ticket.id}/", {"status": "closed"}, format="json"),
        viewer.post(f"{S}{ticket.id}/attachments/", {"file": pdf()}, format="multipart"),
        viewer.delete(f"{S}{ticket.id}/"),
        viewer.post(S, {"organization": str(desk["org_a"].id), "subject": "s", "description": "d"}),
        viewer.post("/api/notices/", {"organization": str(desk["org_a"].id), "title": "x"}),
    ]
    assert [w.status_code for w in writes] == [403] * 6
    assert staff().get(f"{S}{ticket.id}/").status_code == 200
    assert Ticket.objects.get(pk=ticket.id).staff_unread is False


def test_a_metrics_delivery_key_opens_no_ticket_endpoint(desk):
    made = staff().post("/api/report-metrics-keys/", {"name": "zabbix"}, format="json")
    key = client(made.json()["key"])
    for path in (S, f"{S}{desk['ticket_a'].id}/", "/api/notices/", P, "/api/portal/notices"):
        assert key.get(path).status_code == 401, path


# ── 4. Workflow ────────────────────────────────────────────────────────


def test_customer_opens_a_ticket_and_it_lands_in_the_queue(tenants):  # noqa: F811
    c = customer(tenants["acct_a"])
    r = c.post(
        P, {"subject": "  Cannot log in  ", "description": "Since 9am", "priority": "high"},
        format="json",
    )
    assert r.status_code == 201, r.json()
    made = r.json()
    assert made["key"] == "SUP-1001" and made["subject"] == "Cannot log in"
    assert made["status_label"] == "With AMS Support" and made["opened_by_me"] is True
    queue = staff().get(S).json()["results"]
    assert [(t["key"], t["organization_name"], t["unread"]) for t in queue] == [
        ("SUP-1001", "Alpha Health", True)
    ]
    second = c.post(P, {"subject": "Another", "description": "x"}, format="json").json()
    assert second["key"] == "SUP-1002" and second["priority"] == "normal"
    assert TicketCounter.objects.get().last_number == 1002


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"subject": "", "description": "x"}, "subject"),
        ({"subject": "x", "description": "  "}, "description"),
        ({"subject": "x" * 201, "description": "x"}, "too long"),
        ({"subject": "x", "description": "x", "priority": "apocalyptic"}, "priority"),
    ],
)
def test_invalid_tickets_are_refused_with_a_reason(tenants, body, problem):  # noqa: F811
    r = customer(tenants["acct_a"]).post(P, body, format="json")
    assert r.status_code == 400 and problem in r.json()["detail"]
    assert not Ticket.objects.exists()


def test_the_conversation_moves_the_ticket_between_queues(desk):
    ticket, c, s = desk["ticket_a"], customer(desk["acct_a"]), staff()
    url, surl = f"{P}/{ticket.id}", f"{S}{ticket.id}/"

    # Staff ask a question and hand the ticket back to the customer.
    r = s.post(surl + "comments/", {"body": "Which printer?", "status": "pending"}, format="json")
    assert r.status_code == 201 and r.json()["status"] == "pending"
    listed = c.get(P).json()[0]
    assert listed["status_label"] == "Waiting for your reply" and listed["has_update"] is True

    # Reading it clears the "new" marker; replying sends it back to support.
    assert c.get(url).json()["has_update"] is False
    r = c.post(url + "/comments", {"body": "The one on ward 3"}, format="json")
    assert r.json()["status"] == "open"
    assert ticket.key in [t["key"] for t in s.get(S + "?unread=1").json()["results"]]
    s.get(surl)  # an admin opens it
    assert ticket.key not in [t["key"] for t in s.get(S + "?unread=1").json()["results"]]

    # Staff resolve it; the customer reopens by replying.
    assert s.patch(surl, {"status": "resolved"}, format="json").json()["status"] == "resolved"
    assert Ticket.objects.get(pk=ticket.id).resolved_at is not None
    assert c.post(url + "/comments", {"body": "Still broken"}, format="json").json()[
        "status"
    ] == "open"
    assert Ticket.objects.get(pk=ticket.id).resolved_at is None

    # The customer can also say it is fixed.
    r = c.post(url + "/resolve")
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    events = [m["body"] for m in r.json()["comments"] if m["kind"] == "event"]
    # Worded for the customer, not in the staff's queue names.
    assert events[-1] == "Status changed from With AMS Support to Resolved."
    assert "Status changed from Waiting for your reply to With AMS Support." in events
    assert Ticket.objects.get(pk=ticket.id).staff_unread is True
    staff_view = s.get(surl).json()["comments"]
    assert staff_view[-1]["body"] == "Status changed from Waiting for support to Resolved."


def test_a_closed_ticket_takes_no_more_replies_from_the_customer(desk):
    ticket, c = desk["ticket_a"], customer(desk["acct_a"])
    assert staff().patch(f"{S}{ticket.id}/", {"status": "closed"}, format="json").status_code == 200
    detail = c.get(f"{P}/{ticket.id}").json()
    assert detail["can_reply"] is False and detail["status_label"] == "Closed"
    r = c.post(f"{P}/{ticket.id}/comments", {"body": "one more thing"}, format="json")
    assert r.status_code == 409 and ticket.key in r.json()["detail"]
    assert c.post(f"{P}/{ticket.id}/resolve").status_code == 409
    assert (
        c.post(f"{P}/{ticket.id}/attachments", {"file": pdf()}, format="multipart").status_code
        == 409
    )
    # Staff can still annotate it, and can reopen it.
    s = staff()
    note = {"body": "post-mortem", "internal": True}
    assert s.post(f"{S}{ticket.id}/comments/", note, format="json").status_code == 201
    assert s.patch(f"{S}{ticket.id}/", {"status": "open"}, format="json").json()["status"] == "open"
    assert Ticket.objects.get(pk=ticket.id).closed_at is None


def test_staff_work_a_ticket_and_open_one_on_a_customers_behalf(desk):
    s, ticket = staff(), desk["ticket_a"]
    r = s.patch(
        f"{S}{ticket.id}/",
        {"priority": "urgent", "assignee_email": "Lead@IMT.ca", "subject": "Printer down, ward 3"},
        format="json",
    )
    assert r.status_code == 200
    out = r.json()
    assert (out["priority"], out["assignee_email"], out["subject"]) == (
        "urgent", "lead@imt.ca", "Printer down, ward 3",
    )
    assert out["comments"][-1]["body"] == "Priority changed from Normal to Urgent."
    assert s.patch(f"{S}{ticket.id}/", {"status": "nonsense"}, format="json").status_code == 400

    summary = s.get(f"{S}summary/").json()
    assert summary["by_status"]["open"] == 2 and summary["urgent"] == 1
    assert summary["unassigned"] == 1

    made = s.post(
        S,
        {"organization": str(desk["org_b"].id), "subject": "Cert expiring", "description": "30d"},
        format="json",
    )
    assert made.status_code == 201
    listed = customer(desk["acct_b"]).get(P).json()
    newest = next(t for t in listed if t["subject"] == "Cert expiring")
    assert newest["opened_by"] == "AMS Support" and newest["has_update"] is True
    assert s.post(S, {"subject": "x", "description": "y"}, format="json").status_code == 400


def test_queue_filters(desk):
    s = staff()
    services.update_ticket(desk["ticket_b"], STAFF, status="resolved", assignee_email="x@imt.ca")
    keys = lambda q: [t["key"] for t in s.get(S + q).json()["results"]]  # noqa: E731
    a, b = desk["ticket_a"].key, desk["ticket_b"].key
    assert keys("") == [a]  # active only by default
    assert sorted(keys("?status=all")) == sorted([a, b])
    assert keys("?status=resolved") == [b]
    assert keys(f"?status=all&organization={desk['org_b'].id}") == [b]
    assert keys("?status=all&q=bravo") == [b] and keys(f"?status=all&q={a}") == [a]
    assert keys("?status=all&assignee=none") == [a]
    assert keys("?status=all&assignee=x@imt.ca") == [b]


# ── 5. Attachments ─────────────────────────────────────────────────────


def test_customer_attaches_a_file_and_staff_download_it(desk):
    ticket, c = desk["ticket_a"], customer(desk["acct_a"])
    services.update_ticket(ticket, STAFF, status="pending")
    upload = SimpleUploadedFile("Screen Shot.PNG", b"\x89PNG fake", content_type="text/html")
    r = c.post(f"{P}/{ticket.id}/attachments", {"file": upload}, format="multipart")
    assert r.status_code == 201, r.json()
    made = TicketAttachment.objects.get(pk=r.json()["id"])
    # The type comes from the extension, not from what the client claimed.
    assert made.content_type == "image/png" and made.uploaded_by_email == "ann@alpha.example.com"
    assert made.storage_key == f"tickets/{desk['org_a'].id}/{ticket.id}/{made.id}.png"
    assert Ticket.objects.get(pk=ticket.id).status == TicketStatus.OPEN  # back with support

    got = staff().get(f"{S}{ticket.id}/attachments/{made.id}/")
    assert got.status_code == 200 and got.content == b"\x89PNG fake"
    assert got["Content-Disposition"] == 'attachment; filename="Screen Shot.PNG"'
    assert got["X-Content-Type-Options"] == "nosniff" and got["Cache-Control"] == "no-store"
    mine = c.get(f"{P}/{ticket.id}/attachments/{made.id}")
    assert mine["Content-Disposition"].startswith("attachment;")


@pytest.mark.parametrize(
    "name", ["page.html", "run.exe", "script.js", "macro.docm", "noextension", "image.svg", ".pdf"]
)
def test_file_types_outside_the_list_are_refused(desk, name):
    upload = SimpleUploadedFile(name, b"<script>alert(1)</script>", content_type="application/pdf")
    r = customer(desk["acct_a"]).post(
        f"{P}/{desk['ticket_a'].id}/attachments", {"file": upload}, format="multipart"
    )
    assert r.status_code == 400 and "not accepted" in r.json()["detail"]
    assert desk["ticket_a"].attachments.count() == 2


def test_attachment_limits_and_hostile_names(desk, monkeypatch):
    ticket, c = desk["ticket_a"], customer(desk["acct_a"])
    url = f"{P}/{ticket.id}/attachments"
    r = c.post(url, {"file": pdf("../../../etc/cron.d/evil.pdf")}, format="multipart")
    assert r.status_code == 201 and r.json()["filename"] == "evil.pdf"
    key = TicketAttachment.objects.get(pk=r.json()["id"]).storage_key
    assert ".." not in key and "evil" not in key  # nothing from the client is in the path

    assert c.post(url, {}, format="multipart").status_code == 400
    assert c.post(url, {"file": pdf(data=b"")}, format="multipart").status_code == 400
    monkeypatch.setattr(services, "MAX_ATTACHMENT_BYTES", 8)
    assert c.post(url, {"file": pdf()}, format="multipart").status_code == 413
    monkeypatch.setattr(services, "MAX_ATTACHMENT_BYTES", 10**7)
    monkeypatch.setattr(services, "MAX_ATTACHMENTS_PER_TICKET", 3)
    assert c.post(url, {"file": pdf()}, format="multipart").status_code == 409


def test_a_failed_upload_records_nothing(desk, monkeypatch):
    def broken(key, data, content_type):
        raise RuntimeError("storage is down")

    monkeypatch.setattr(storage, "put", broken)
    with pytest.raises(RuntimeError):
        customer(desk["acct_a"]).post(
            f"{P}/{desk['ticket_a'].id}/attachments", {"file": pdf()}, format="multipart"
        )
    assert desk["ticket_a"].attachments.count() == 2


# ── 6. Notices (staff side) ────────────────────────────────────────────


def test_staff_post_edit_and_withdraw_a_notice(desk):
    s = staff()
    body = {
        "organization": str(desk["org_a"].id),
        "title": "  Patching this Saturday  ",
        "body": "PROD will be unavailable 02:00 to 04:00.",
        "severity": "warning",
    }
    made = s.post("/api/notices/", body, format="json")
    assert made.status_code == 201, made.json()
    notice = made.json()
    assert notice["title"] == "Patching this Saturday" and notice["is_active"] is True
    assert notice["created_by_email"] == "tech@imt.ca"
    seen = customer(desk["acct_a"]).get("/api/portal/notices").json()
    assert [n["title"] for n in seen] == ["Patching this Saturday"]
    assert customer(desk["acct_b"]).get("/api/portal/notices").json() == []

    past = (timezone.now() - timedelta(days=1)).isoformat()
    bad = s.patch(f"/api/notices/{notice['id']}/", {"expires_at": past}, format="json")
    assert bad.status_code == 400
    assert s.post("/api/notices/", {**body, "title": " "}, format="json").status_code == 400
    assert s.post("/api/notices/", {**body, "severity": "doom"}, format="json").status_code == 400

    assert s.delete(f"/api/notices/{notice['id']}/").status_code == 204
    assert customer(desk["acct_a"]).get("/api/portal/notices").json() == []
    assert s.get(f"/api/notices/?organization={desk['org_a'].id}").json() == []


def test_ticket_numbers_are_unique_across_customers(tenants):  # noqa: F811
    numbers = [
        services.open_ticket(
            tenants[f"org_{x}"], cust(tenants[f"acct_{x}"]), subject="s", description="d"
        ).number
        for x in "abab"
    ]
    assert numbers == [1001, 1002, 1003, 1004]
    assert TicketPriority.NORMAL == "normal"
