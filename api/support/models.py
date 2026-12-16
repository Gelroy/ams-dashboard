"""Customer support: tickets and notices (Phase 3).

  Ticket            a request from one customer; has a thread
  TicketComment     a message in the thread — public, or an internal note
                    that only staff ever see — or a status event
  TicketAttachment  a file on a ticket, stored privately and streamed
                    through the API after an ownership check
  Notice            a message staff post to one customer's portal
  TicketNotification  an email sent (or, with sending off, recorded)
                    when a ticket changed
  TicketCounter     the source of the readable SUP-nnnn numbers

Everything a customer can reach is scoped to their own organization
(portal/tickets.py), and internal notes and their files are filtered out
of every customer response.
"""

import uuid

from django.db import models
from django.db.models import Q
from django.utils import timezone

from customers.models import Organization, SoftDeleteModel


class TicketStatus(models.TextChoices):
    OPEN = "open", "Waiting for support"
    PENDING = "pending", "Waiting for customer"
    RESOLVED = "resolved", "Resolved"
    CLOSED = "closed", "Closed"


#: How each status reads to a customer, in the portal and in reports.
CUSTOMER_STATUS = {
    TicketStatus.OPEN: "With AMS Support",
    TicketStatus.PENDING: "Waiting for your reply",
    TicketStatus.RESOLVED: "Resolved",
    TicketStatus.CLOSED: "Closed",
}

#: What customers see as the author of anything staff write.
STAFF_PUBLIC_NAME = "AMS Support"

#: Statuses in which work is still going on.
ACTIVE_STATUSES = [TicketStatus.OPEN, TicketStatus.PENDING]


class TicketPriority(models.TextChoices):
    LOW = "low", "Low"
    NORMAL = "normal", "Normal"
    HIGH = "high", "High"
    URGENT = "urgent", "Urgent"


class AuthorType(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    STAFF = "staff", "Staff"


class CommentKind(models.TextChoices):
    COMMENT = "comment", "Comment"
    EVENT = "event", "Event"  # e.g. a status change, written by the system


class TicketCounter(models.Model):
    """One row. Locked while a ticket takes the next number, so numbers
    are unique and gap-free without relying on a database sequence."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    last_number = models.IntegerField(default=1000)

    class Meta:
        db_table = "support_ticket_counter"


class Ticket(SoftDeleteModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="support_tickets"
    )
    number = models.IntegerField(unique=True)
    subject = models.TextField()
    description = models.TextField()
    priority = models.CharField(
        max_length=8, choices=TicketPriority.choices, default=TicketPriority.NORMAL
    )
    status = models.CharField(
        max_length=10, choices=TicketStatus.choices, default=TicketStatus.OPEN
    )
    opened_by_type = models.CharField(max_length=8, choices=AuthorType.choices)
    opened_by_account = models.ForeignKey(
        "portal.PortalAccount", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Kept as text so the ticket still reads after an account is removed.
    opened_by_name = models.TextField(blank=True, default="")
    opened_by_email = models.TextField(blank=True, default="")
    assignee_email = models.TextField(blank=True, default="")
    #: Something changed that the customer has not looked at yet.
    customer_unread = models.BooleanField(default=False)
    #: The customer did something staff have not looked at yet.
    staff_unread = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_activity_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "support_tickets"
        ordering = ["-last_activity_at"]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["status", "last_activity_at"]),
        ]

    def __str__(self):
        return f"{self.key} {self.subject}"

    @property
    def key(self) -> str:
        return f"SUP-{self.number}"

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


class TicketComment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="comments")
    kind = models.CharField(max_length=8, choices=CommentKind.choices, default=CommentKind.COMMENT)
    author_type = models.CharField(max_length=8, choices=AuthorType.choices)
    author_account = models.ForeignKey(
        "portal.PortalAccount", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    author_name = models.TextField(blank=True, default="")
    author_email = models.TextField(blank=True, default="")
    body = models.TextField(blank=True, default="")
    #: A staff-only note. Never returned to a customer.
    is_internal = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "support_ticket_comments"
        ordering = ["created_at", "id"]


class TicketAttachment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="attachments")
    comment = models.ForeignKey(
        TicketComment, on_delete=models.SET_NULL, null=True, blank=True, related_name="attachments"
    )
    filename = models.TextField()
    content_type = models.TextField()
    size = models.IntegerField()
    sha256 = models.CharField(max_length=64)
    storage_key = models.TextField()
    uploaded_by_type = models.CharField(max_length=8, choices=AuthorType.choices)
    uploaded_by_name = models.TextField(blank=True, default="")
    uploaded_by_email = models.TextField(blank=True, default="")
    #: Attached to an internal note. Never listed for or served to a customer.
    is_internal = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "support_ticket_attachments"
        ordering = ["created_at", "id"]


class Audience(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    STAFF = "staff", "Staff"


class NotifyReason(models.TextChoices):
    OPENED = "opened", "Ticket opened"
    REPLY = "reply", "Reply"
    FILE = "file", "File added"
    STATUS = "status", "Status changed"


class TicketNotification(models.Model):
    """One email about a ticket to one address: sent, or only recorded
    while email sending is off. Staff see this trail; customers never do."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="notifications")
    comment = models.ForeignKey(
        TicketComment, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    audience = models.CharField(max_length=8, choices=Audience.choices)
    reason = models.CharField(max_length=8, choices=NotifyReason.choices)
    portal_account = models.ForeignKey(
        "portal.PortalAccount", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    email = models.TextField()
    #: reports.models.NotificationStatus: sent / logged / failed.
    status = models.CharField(max_length=12)
    detail = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "support_ticket_notifications"
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["ticket", "email", "created_at"])]


class NoticeSeverity(models.TextChoices):
    INFO = "info", "Information"
    WARNING = "warning", "Warning"
    CRITICAL = "critical", "Critical"


class Notice(SoftDeleteModel):
    """A message from staff shown in one customer's portal until it
    expires or is removed."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="notices")
    title = models.TextField()
    body = models.TextField(blank=True, default="")
    severity = models.CharField(
        max_length=8, choices=NoticeSeverity.choices, default=NoticeSeverity.INFO
    )
    published_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_by_email = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "support_notices"
        ordering = ["-published_at"]

    @staticmethod
    def active_filter(now=None) -> Q:
        now = now or timezone.now()
        return Q(published_at__lte=now) & (Q(expires_at__isnull=True) | Q(expires_at__gt=now))
