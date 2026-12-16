"""Email people when a ticket changes.

An email never carries anything a ticket says: no subject, no message,
no file. It names the ticket by its number and links to the portal (or,
for staff, the dashboard), where the reader has to sign in. That is the
same rule the report emails follow (reports/notifications.py).

Who is told

  Customers, when AMS Support opens a ticket for them, replies, adds a
  file or changes the status. Internal notes and internal files are
  never announced. Recipients are the people at that customer who are
  on the ticket — whoever opened it and anyone who has replied — and
  who can still sign in. When nobody at the customer is on the ticket
  yet (support opened it), every active portal user at that customer is
  told instead. Nobody at any other customer can ever be a recipient.

  Staff, when a customer opens a ticket, replies or adds a file. A new
  ticket goes to SUPPORT_NOTIFY_EMAILS. Later activity goes to the
  ticket's assignee when that address is a staff address, otherwise to
  SUPPORT_NOTIFY_EMAILS. With that setting empty and no assignee, staff
  are not emailed and nothing is recorded.

Quiet period

  A reply or a file that arrives within QUIET of the last email to the
  same person about the same ticket, while that ticket is still unread
  on their side, is not announced again: one email already tells them
  to go and look. Status changes are always announced.

PORTAL_EMAIL_MODE decides whether anything is really sent ("ses") or
only recorded ("log", the default). Either way each email is a
TicketNotification row, which staff see on the ticket. When
PORTAL_EMAIL_ALLOW lists addresses, only those are really sent to
(portal/outbound.py).

Nothing here may break a ticket action: every failure is logged and
swallowed.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import boto3
from django.conf import settings
from django.utils import timezone

from portal.models import PortalAccount, PortalAccountStatus
from portal.outbound import held_back
from portal.services import is_staff_domain
from reports.models import NotificationStatus

from .models import (
    CUSTOMER_STATUS,
    STAFF_PUBLIC_NAME,
    Audience,
    AuthorType,
    NotifyReason,
    Ticket,
    TicketNotification,
    TicketPriority,
    TicketStatus,
)

log = logging.getLogger(__name__)

QUIET = timedelta(minutes=15)
_FOLDABLE = {NotifyReason.REPLY, NotifyReason.FILE}


def customer_recipients(ticket: Ticket) -> list[PortalAccount]:
    """Portal users to tell about this ticket. Always and only people at
    the ticket's own customer."""
    accounts = [
        a
        for a in PortalAccount.objects.filter(
            org_user__organization=ticket.organization, status=PortalAccountStatus.ACTIVE
        ).select_related("org_user__organization")
        if a.is_usable()
    ]
    on_ticket = {ticket.opened_by_account_id} | set(
        ticket.comments.filter(author_type=AuthorType.CUSTOMER, is_internal=False).values_list(
            "author_account_id", flat=True
        )
    )
    chosen = [a for a in accounts if a.id in on_ticket] or accounts
    return sorted(chosen, key=lambda a: a.email_lower)


def _is_staff_address(email: str) -> bool:
    from staff.models import Staff

    return (
        email in settings.SUPPORT_NOTIFY_EMAILS
        or is_staff_domain(email)
        or Staff.objects.filter(email__iexact=email).exists()
    )


def staff_recipients(ticket: Ticket, reason: str) -> list[str]:
    assignee = (ticket.assignee_email or "").strip().lower()
    if reason != NotifyReason.OPENED and "@" in assignee and _is_staff_address(assignee):
        return [assignee]
    return list(settings.SUPPORT_NOTIFY_EMAILS)


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def customer_message(ticket: Ticket, reason: str) -> tuple[str, str]:
    key, who = ticket.key, STAFF_PUBLIC_NAME
    status = CUSTOMER_STATUS[TicketStatus(ticket.status)]
    subject, line = {
        NotifyReason.OPENED: (
            f"{who} opened ticket {key} for you",
            f"{who} has opened ticket {key} on your behalf.",
        ),
        NotifyReason.REPLY: (
            f"{who} replied to ticket {key}",
            f"{who} has replied to ticket {key}.",
        ),
        NotifyReason.FILE: (
            f"{who} added a file to ticket {key}",
            f"{who} has added a file to ticket {key}.",
        ),
        NotifyReason.STATUS: (
            f"Ticket {key}: {status}",
            f"The status of ticket {key} has changed.",
        ),
    }[NotifyReason(reason)]
    url = f"https://{settings.PORTAL_HOST}/tickets/{ticket.id}" if settings.PORTAL_HOST else ""
    body = (
        f"Hello,\n\n{line}\nStatus: {status}\n\n"
        + (
            f"Sign in to the AMS Customer Portal to read it:\n{url}\n\n"
            if url
            else "Sign in to the AMS Customer Portal to read it.\n\n"
        )
        + "For your security this email does not include what the ticket says.\n\n"
        "AMS Team\n"
    )
    return subject, body


def staff_message(ticket: Ticket, reason: str) -> tuple[str, str]:
    key, customer = ticket.key, _one_line(ticket.organization.display_name)
    what = {
        NotifyReason.OPENED: f"New ticket from {customer}",
        NotifyReason.REPLY: f"{customer} replied",
        NotifyReason.FILE: f"{customer} added a file",
        NotifyReason.STATUS: f"{customer} changed the status",
    }[NotifyReason(reason)]
    subject = f"[{key}] {what}"
    host = settings.DASHBOARD_HOST
    url = f"https://{host}/tickets/{ticket.id}" if host else ""
    body = (
        f"{what}.\n\n"
        f"Ticket:   {key}\n"
        f"Customer: {customer}\n"
        f"Priority: {TicketPriority(ticket.priority).label}\n"
        f"Status:   {TicketStatus(ticket.status).label}\n\n"
        + (f"Open it in the dashboard:\n{url}\n" if url else "Open it in the dashboard queue.\n")
    )
    return subject, body


def _deliver(to: str, subject: str, body: str) -> tuple[str, str]:
    if settings.PORTAL_EMAIL_MODE != "ses":
        return NotificationStatus.LOGGED, "Email sending is off (PORTAL_EMAIL_MODE=log)."
    held = held_back(to)
    if held:
        return NotificationStatus.LOGGED, held
    try:
        boto3.client("sesv2", region_name=settings.COGNITO_REGION or None).send_email(
            FromEmailAddress=settings.PORTAL_EMAIL_FROM,
            Destination={"ToAddresses": [to]},
            Content={"Simple": {"Subject": {"Data": subject}, "Body": {"Text": {"Data": body}}}},
        )
        return NotificationStatus.SENT, ""
    except Exception as e:  # noqa: BLE001 — one bad address must not stop the rest
        log.exception("ticket notification failed")
        return NotificationStatus.FAILED, str(e)[:500]


def _recently_told(ticket: Ticket, email: str) -> bool:
    return TicketNotification.objects.filter(
        ticket=ticket,
        email=email,
        created_at__gte=timezone.now() - QUIET,
        status__in=[NotificationStatus.SENT, NotificationStatus.LOGGED],
    ).exists()


def _ticket_changed(ticket_id, *, by_staff, reason, comment_id, already_waiting):
    ticket = Ticket.objects.select_related("organization").filter(pk=ticket_id).first()
    if ticket is None:
        return []
    if by_staff:
        audience = Audience.CUSTOMER
        subject, body = customer_message(ticket, reason)
        targets = [(a.email_lower, a) for a in customer_recipients(ticket)]
    else:
        audience = Audience.STAFF
        subject, body = staff_message(ticket, reason)
        targets = [(e, None) for e in staff_recipients(ticket, reason)]
    fold = already_waiting and reason in _FOLDABLE
    sent = []
    for email, account in targets:
        if fold and _recently_told(ticket, email):
            continue
        status, detail = _deliver(email, subject, body)
        sent.append(
            TicketNotification.objects.create(
                ticket=ticket,
                comment_id=comment_id,
                audience=audience,
                reason=reason,
                portal_account=account,
                email=email,
                status=status,
                detail=detail,
            )
        )
    return sent


def ticket_changed(
    ticket_id, *, by_staff: bool, reason: str, comment_id=None, already_waiting: bool = False
) -> list[TicketNotification]:
    """Tell the other side that something they can see has changed.
    ``by_staff`` says who acted, so who is told is the opposite side."""
    try:
        return _ticket_changed(
            ticket_id,
            by_staff=by_staff,
            reason=reason,
            comment_id=comment_id,
            already_waiting=already_waiting,
        )
    except Exception:  # noqa: BLE001 — an email must never break a ticket action
        log.exception("ticket notification crashed for ticket %s", ticket_id)
        return []
