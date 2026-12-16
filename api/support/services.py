"""Ticket workflow. Views stay thin: every rule about who may do what to
a ticket, and what that does to its status and "unread" flags, is here.

Status:

    open      waiting for support   (new tickets; any customer reply)
    pending   waiting for customer  (staff choose it when they need an answer)
    resolved  fixed, as far as anyone knows; a customer reply reopens it
    closed    final; nobody replies, the customer opens a new ticket

A customer may open, reply, attach and mark resolved — only on their own
organization's tickets, which the portal views guarantee before calling
in here. Staff may do everything, including internal notes that are never
shown to a customer.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import partial
from pathlib import PurePosixPath

from django.db import transaction
from django.utils import timezone

from customers.models import Organization
from reports import storage

from . import notifications
from .models import (
    STAFF_PUBLIC_NAME,  # noqa: F401 — re-exported for the portal views
    AuthorType,
    CommentKind,
    NotifyReason,
    Ticket,
    TicketAttachment,
    TicketComment,
    TicketCounter,
    TicketPriority,
    TicketStatus,
)

MAX_SUBJECT = 200
MAX_BODY = 20_000
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_TICKET = 30
#: Extension → the content type we serve it with. Nothing that a browser
#: would run or render as a page; downloads are always sent as attachments.
ALLOWED_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
}


class SupportError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Actor:
    """Who is acting. Built by the views from the authenticated principal,
    never from anything the client sent."""

    type: str  # AuthorType
    name: str
    email: str
    account: object | None = None  # PortalAccount for customers

    @property
    def is_staff(self) -> bool:
        return self.type == AuthorType.STAFF


def customer_actor(principal) -> Actor:
    user = principal.org_user
    name = user.local_display_name or user.display_name or principal.email
    return Actor(AuthorType.CUSTOMER, name, principal.email, principal.account)


def staff_actor(email: str) -> Actor:
    from staff.models import Staff

    known = Staff.objects.filter(email__iexact=email).first() if email else None
    return Actor(AuthorType.STAFF, known.name if known else (email or "Staff"), email or "")


def _clean(text, limit: int, what: str, *, required: bool = True) -> str:
    text = str(text or "").replace("\x00", "").strip()
    if required and not text:
        raise SupportError(f"{what} cannot be empty.")
    if len(text) > limit:
        raise SupportError(f"{what} is too long (limit {limit:,} characters).")
    return text


def _choice(value, choices, what: str) -> str:
    if value not in choices.values:
        raise SupportError(f"{what} must be one of: {', '.join(choices.values)}.")
    return value


def _next_number() -> int:
    counter, _ = TicketCounter.objects.select_for_update().get_or_create(pk=1)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return counter.last_number


def _event(ticket: Ticket, actor: Actor, text: str) -> None:
    TicketComment.objects.create(
        ticket=ticket,
        kind=CommentKind.EVENT,
        author_type=actor.type,
        author_account=actor.account,
        author_name=actor.name,
        author_email=actor.email,
        body=text,
    )


def _touch(ticket: Ticket, actor: Actor) -> None:
    """Record activity and flip the unread flag for the other side."""
    ticket.last_activity_at = timezone.now()
    if actor.is_staff:
        ticket.customer_unread, ticket.staff_unread = True, False
    else:
        ticket.customer_unread, ticket.staff_unread = False, True


def _waiting(ticket: Ticket, actor: Actor) -> bool:
    """Has the other side already got news on this ticket they have not
    looked at? Read before _touch(); see notifications.QUIET."""
    return ticket.customer_unread if actor.is_staff else ticket.staff_unread


def _announce(ticket: Ticket, actor: Actor, reason: str, *, comment=None, waiting=False) -> None:
    """Email the other side once this change is committed. Never before:
    a rolled-back change must not be announced."""
    transaction.on_commit(
        partial(
            notifications.ticket_changed,
            ticket.pk,
            by_staff=actor.is_staff,
            reason=str(reason),
            comment_id=comment.pk if comment else None,
            already_waiting=waiting,
        )
    )


def _set_status(ticket: Ticket, status: str, actor: Actor) -> bool:
    if status == ticket.status:
        return False
    old = TicketStatus(ticket.status).label
    ticket.status = status
    now = timezone.now()
    if status == TicketStatus.RESOLVED:
        ticket.resolved_at = now
    elif status == TicketStatus.CLOSED:
        ticket.closed_at = now
        ticket.resolved_at = ticket.resolved_at or now
    else:
        ticket.resolved_at = ticket.closed_at = None
    _event(ticket, actor, f"Status changed from {old} to {TicketStatus(status).label}.")
    return True


@transaction.atomic
def open_ticket(
    org: Organization, actor: Actor, *, subject, description, priority=TicketPriority.NORMAL
) -> Ticket:
    ticket = Ticket.objects.create(
        organization=org,
        number=_next_number(),
        subject=_clean(subject, MAX_SUBJECT, "The subject"),
        description=_clean(description, MAX_BODY, "The description"),
        priority=_choice(priority or TicketPriority.NORMAL, TicketPriority, "priority"),
        opened_by_type=actor.type,
        opened_by_account=actor.account,
        opened_by_name=actor.name,
        opened_by_email=actor.email,
        # Opened by staff on a customer's behalf: the customer has news.
        customer_unread=actor.is_staff,
        staff_unread=not actor.is_staff,
    )
    _announce(ticket, actor, NotifyReason.OPENED)
    return ticket


@transaction.atomic
def add_comment(
    ticket: Ticket, actor: Actor, *, body, internal: bool = False, status: str | None = None
) -> TicketComment:
    """Post to the thread. ``internal`` and ``status`` are staff-only and
    ignored for customers, whose reply always puts the ticket back in the
    support queue."""
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    internal = bool(internal) and actor.is_staff
    if ticket.status == TicketStatus.CLOSED and not internal:
        raise SupportError(
            "This ticket is closed. Open a new ticket and mention "
            f"{ticket.key} if it is about the same thing.",
            409,
        )
    comment = TicketComment.objects.create(
        ticket=ticket,
        author_type=actor.type,
        author_account=actor.account,
        author_name=actor.name,
        author_email=actor.email,
        body=_clean(body, MAX_BODY, "The message"),
        is_internal=internal,
    )
    if internal:
        ticket.save(update_fields=["updated_at"])  # nothing the customer can notice
        return comment  # and nothing is emailed to anyone
    waiting = _waiting(ticket, actor)
    _touch(ticket, actor)
    if actor.is_staff:
        if status:
            _set_status(ticket, _choice(status, TicketStatus, "status"), actor)
    else:
        _set_status(ticket, TicketStatus.OPEN, actor)
    ticket.save()
    _announce(ticket, actor, NotifyReason.REPLY, comment=comment, waiting=waiting)
    return comment


@transaction.atomic
def update_ticket(ticket: Ticket, actor: Actor, **changes) -> Ticket:
    """Staff edits: status, priority, assignee_email, subject."""
    if not actor.is_staff:
        raise SupportError("Only staff can change a ticket's details.", 403)
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    visible = False
    if changes.get("subject") is not None:
        ticket.subject = _clean(changes["subject"], MAX_SUBJECT, "The subject")
    if changes.get("assignee_email") is not None:
        ticket.assignee_email = _clean(
            changes["assignee_email"], 254, "The assignee", required=False
        ).lower()
    if changes.get("priority") is not None:
        new = _choice(changes["priority"], TicketPriority, "priority")
        if new != ticket.priority:
            old = TicketPriority(ticket.priority).label
            ticket.priority = new
            _event(ticket, actor, f"Priority changed from {old} to {TicketPriority(new).label}.")
            visible = True
    status_changed = False
    if changes.get("status") is not None:
        status_changed = _set_status(
            ticket, _choice(changes["status"], TicketStatus, "status"), actor
        )
    if visible or status_changed:
        _touch(ticket, actor)
    ticket.save()
    if status_changed:
        _announce(ticket, actor, NotifyReason.STATUS)
    return ticket


@transaction.atomic
def resolve_by_customer(ticket: Ticket, actor: Actor) -> Ticket:
    ticket = Ticket.objects.select_for_update().get(pk=ticket.pk)
    if ticket.status == TicketStatus.CLOSED:
        raise SupportError("This ticket is already closed.", 409)
    if _set_status(ticket, TicketStatus.RESOLVED, actor):
        _touch(ticket, actor)
        ticket.save()
    return ticket


def mark_seen(ticket: Ticket, *, by_staff: bool) -> None:
    field = "staff_unread" if by_staff else "customer_unread"
    if getattr(ticket, field):
        # update(), not save(): looking at a ticket is not activity.
        Ticket.objects.filter(pk=ticket.pk).update(**{field: False})
        setattr(ticket, field, False)


def _safe_filename(name: str) -> str:
    name = PurePosixPath(str(name or "").replace("\\", "/")).name
    name = re.sub(r'[\x00-\x1f\x7f"<>|:*?]', "", name).strip(" .")
    if len(name) > 150:
        stem, suffix = PurePosixPath(name).stem, PurePosixPath(name).suffix
        name = stem[: 150 - len(suffix)] + suffix
    return name


def add_attachment(
    ticket: Ticket, actor: Actor, upload, *, internal: bool = False, comment=None
) -> TicketAttachment:
    """Store an uploaded file against a ticket. ``upload`` is a Django
    UploadedFile. The type is decided by the file's extension from a fixed
    list, never by what the client claims."""
    internal = bool(internal) and actor.is_staff
    if ticket.status == TicketStatus.CLOSED and not internal:
        raise SupportError("This ticket is closed, so files can no longer be added.", 409)
    filename = _safe_filename(getattr(upload, "name", ""))
    suffix = PurePosixPath(filename).suffix.lower()
    if not filename or suffix not in ALLOWED_TYPES:
        allowed = ", ".join(sorted(e.lstrip(".") for e in ALLOWED_TYPES))
        raise SupportError(f"That file type is not accepted. Accepted: {allowed}.")
    if upload.size > MAX_ATTACHMENT_BYTES:
        raise SupportError(
            f"The file is too large (limit {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB).", 413
        )
    if upload.size == 0:
        raise SupportError("The file is empty.")
    if ticket.attachments.count() >= MAX_ATTACHMENTS_PER_TICKET:
        raise SupportError(f"A ticket can hold {MAX_ATTACHMENTS_PER_TICKET} files at most.", 409)
    data = upload.read()
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise SupportError("The file is too large.", 413)
    attachment = TicketAttachment(
        ticket=ticket,
        comment=comment,
        filename=filename,
        content_type=ALLOWED_TYPES[suffix],
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        uploaded_by_type=actor.type,
        uploaded_by_name=actor.name,
        uploaded_by_email=actor.email,
        is_internal=internal,
    )
    # The key holds only ids we generated: no part of it comes from the client.
    attachment.storage_key = f"tickets/{ticket.organization_id}/{ticket.id}/{attachment.id}{suffix}"
    storage.put(attachment.storage_key, data, attachment.content_type)
    with transaction.atomic():
        attachment.save()
        if not internal:
            locked = Ticket.objects.select_for_update().get(pk=ticket.pk)
            waiting = _waiting(locked, actor)
            _touch(locked, actor)
            if not actor.is_staff:
                _set_status(locked, TicketStatus.OPEN, actor)
            locked.save()
            _announce(locked, actor, NotifyReason.FILE, waiting=waiting)
    return attachment


def attachment_bytes(attachment: TicketAttachment) -> bytes:
    return storage.get(attachment.storage_key)
