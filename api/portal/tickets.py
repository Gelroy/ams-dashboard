"""Customer-facing tickets and notices.

Three things keep a customer inside their own organization here:

  1. PortalScopedMixin narrows every queryset to request.user.organization,
     so another customer's ticket is a 404 by list, by id, and through any
     nested route (comments, attachments).
  2. A new ticket is always filed under request.user.organization. Nothing
     the client sends can name a different customer.
  3. Internal notes and files attached to them are filtered out of every
     response built in this module, and an internal attachment is a 404
     even on the customer's own ticket.

Staff are shown to customers as "AMS Support"; staff names and email
addresses are not exposed.
"""

from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from support import services
from support.models import (
    ACTIVE_STATUSES,
    AuthorType,
    CommentKind,
    Notice,
    Ticket,
    TicketPriority,
    TicketStatus,
)
from support.views import attachment_response

from .scoping import PortalScopedMixin

#: How each status reads to a customer.
CUSTOMER_STATUS = {
    TicketStatus.OPEN: "With AMS Support",
    TicketStatus.PENDING: "Waiting for your reply",
    TicketStatus.RESOLVED: "Resolved",
    TicketStatus.CLOSED: "Closed",
}


def _event_text(body: str) -> str:
    """Status events are recorded in the staff's words. Customers read
    them in their own: "Waiting for customer" becomes "Waiting for your
    reply", and so on."""
    for status in TicketStatus:
        body = body.replace(status.label, CUSTOMER_STATUS[status])
    return body


def _error(e: services.SupportError) -> Response:
    return Response({"detail": e.message}, status=e.status)


def _author(author_type: str, name: str) -> str:
    return services.STAFF_PUBLIC_NAME if author_type == AuthorType.STAFF else name


def _attachment(a) -> dict:
    return {
        "id": str(a.id),
        "comment": str(a.comment_id) if a.comment_id else None,
        "filename": a.filename,
        "size": a.size,
        "uploaded_by": _author(a.uploaded_by_type, a.uploaded_by_name),
        "created_at": a.created_at,
    }


def _ticket(t: Ticket, account, *, detail: bool = False) -> dict:
    data = {
        "id": str(t.id),
        "key": t.key,
        "subject": t.subject,
        "priority": t.priority,
        "status": t.status,
        "status_label": CUSTOMER_STATUS[TicketStatus(t.status)],
        "opened_by": _author(t.opened_by_type, t.opened_by_name),
        "opened_by_me": t.opened_by_account_id == account.id,
        "has_update": t.customer_unread,
        "is_active": t.is_active,
        "created_at": t.created_at,
        "last_activity_at": t.last_activity_at,
    }
    if detail:
        data["description"] = t.description
        data["can_reply"] = t.status != TicketStatus.CLOSED
        data["comments"] = [
            {
                "id": str(c.id),
                "kind": c.kind,
                "from_support": c.author_type == AuthorType.STAFF,
                "author": _author(c.author_type, c.author_name),
                "is_me": c.author_account_id == account.id,
                "body": _event_text(c.body) if c.kind == CommentKind.EVENT else c.body,
                "created_at": c.created_at,
            }
            for c in t.comments.filter(is_internal=False)
        ]
        data["attachments"] = [_attachment(a) for a in t.attachments.filter(is_internal=False)]
    return data


class PortalTicketViewSet(PortalScopedMixin, viewsets.GenericViewSet):
    organization_field = "organization"
    queryset = Ticket.objects.all()
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    pagination_class = None

    def list(self, request):
        qs = self.get_queryset()
        if request.query_params.get("status") == "active":
            qs = qs.filter(status__in=ACTIVE_STATUSES)
        return Response([_ticket(t, request.user.account) for t in qs[:500]])

    def retrieve(self, request, pk=None):
        ticket = self.get_object()
        services.mark_seen(ticket, by_staff=False)
        return Response(_ticket(ticket, request.user.account, detail=True))

    def create(self, request):
        priority = request.data.get("priority") or TicketPriority.NORMAL
        try:
            ticket = services.open_ticket(
                request.user.organization,  # never from the request body
                services.customer_actor(request.user),
                subject=request.data.get("subject"),
                description=request.data.get("description"),
                priority=priority,
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_ticket(ticket, request.user.account, detail=True), status=201)

    def _detail(self, request, code: int = 200) -> Response:
        return Response(_ticket(self.get_object(), request.user.account, detail=True), status=code)

    @action(detail=True, methods=["post"])
    def comments(self, request, pk=None):
        try:
            services.add_comment(
                self.get_object(),
                services.customer_actor(request.user),
                body=request.data.get("body"),
            )
        except services.SupportError as e:
            return _error(e)
        return self._detail(request, 201)

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        try:
            services.resolve_by_customer(self.get_object(), services.customer_actor(request.user))
        except services.SupportError as e:
            return _error(e)
        return self._detail(request)

    @action(detail=True, methods=["post"])
    def attachments(self, request, pk=None):
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"detail": "Choose a file to attach."}, status=400)
        try:
            attachment = services.add_attachment(
                self.get_object(), services.customer_actor(request.user), upload
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_attachment(attachment), status=201)

    @action(
        detail=True, methods=["get"], url_path=r"attachments/(?P<attachment_id>[0-9a-fA-F-]{36})"
    )
    def attachment(self, request, pk=None, attachment_id=None):
        found = self.get_object().attachments.filter(pk=attachment_id, is_internal=False).first()
        if found is None:
            return Response({"detail": "Not found."}, status=404)
        return attachment_response(found)


class PortalNoticeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notice
        fields = ["id", "title", "body", "severity", "published_at", "expires_at"]


class PortalNoticeViewSet(PortalScopedMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    """Notices currently in force for the caller's organization."""

    organization_field = "organization"
    queryset = Notice.objects.all()
    serializer_class = PortalNoticeSerializer
    pagination_class = None

    def get_queryset(self):
        return super().get_queryset().filter(Notice.active_filter())
