"""Staff API for the support queue and customer notices.

Dashboard defaults apply: staff authentication, and IsAdminOrReadOnly —
viewers can read the queue, admins work it. Customers never reach these
views; theirs are in portal/tickets.py.
"""

from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from customers.models import Organization
from customers.views import SoftDeleteDestroyMixin

from . import services
from .models import (
    ACTIVE_STATUSES,
    Notice,
    NoticeSeverity,
    Ticket,
    TicketAttachment,
    TicketPriority,
    TicketStatus,
)


def _actor(request) -> services.Actor:
    return services.staff_actor(getattr(request.user, "email", "") or "")


def _error(e: services.SupportError) -> Response:
    return Response({"detail": e.message}, status=e.status)


def attachment_response(attachment: TicketAttachment) -> HttpResponse:
    """Always a download, never rendered in the page that asked for it."""
    response = HttpResponse(
        services.attachment_bytes(attachment), content_type=attachment.content_type
    )
    safe = attachment.filename.replace("\\", "").replace('"', "")
    response["Content-Disposition"] = f'attachment; filename="{safe}"'
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _attachment(a: TicketAttachment) -> dict:
    return {
        "id": str(a.id),
        "comment": str(a.comment_id) if a.comment_id else None,
        "filename": a.filename,
        "content_type": a.content_type,
        "size": a.size,
        "uploaded_by_type": a.uploaded_by_type,
        "uploaded_by_name": a.uploaded_by_name,
        "is_internal": a.is_internal,
        "created_at": a.created_at,
    }


def _ticket(t: Ticket, *, detail: bool = False) -> dict:
    data = {
        "id": str(t.id),
        "key": t.key,
        "organization": str(t.organization_id),
        "organization_name": t.organization.display_name,
        "subject": t.subject,
        "priority": t.priority,
        "status": t.status,
        "status_label": TicketStatus(t.status).label,
        "opened_by_type": t.opened_by_type,
        "opened_by_name": t.opened_by_name,
        "opened_by_email": t.opened_by_email,
        "assignee_email": t.assignee_email,
        "unread": t.staff_unread,
        "customer_unread": t.customer_unread,
        "created_at": t.created_at,
        "last_activity_at": t.last_activity_at,
        "resolved_at": t.resolved_at,
        "closed_at": t.closed_at,
    }
    if detail:
        data["description"] = t.description
        data["comments"] = [
            {
                "id": str(c.id),
                "kind": c.kind,
                "author_type": c.author_type,
                "author_name": c.author_name,
                "author_email": c.author_email,
                "body": c.body,
                "is_internal": c.is_internal,
                "created_at": c.created_at,
            }
            for c in t.comments.all()
        ]
        data["attachments"] = [_attachment(a) for a in t.attachments.all()]
        # The email trail. Staff only: it holds other people's addresses.
        data["notifications"] = [
            {
                "id": str(n.id),
                "audience": n.audience,
                "reason": n.reason,
                "email": n.email,
                "status": n.status,
                "detail": n.detail,
                "created_at": n.created_at,
            }
            for n in t.notifications.all()
        ]
    return data


class TicketViewSet(SoftDeleteDestroyMixin, viewsets.GenericViewSet, mixins.DestroyModelMixin):
    queryset = Ticket.objects.select_related("organization")
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action != "list":
            return qs
        p = self.request.query_params
        wanted = p.get("status") or "active"
        if wanted == "active":
            qs = qs.filter(status__in=ACTIVE_STATUSES)
        elif wanted != "all":
            qs = qs.filter(status__in=[s for s in wanted.split(",") if s in TicketStatus.values])
        if org := p.get("organization"):
            qs = qs.filter(organization_id=org)
        if priority := p.get("priority"):
            qs = qs.filter(priority=priority)
        if p.get("unread") in ("1", "true"):
            qs = qs.filter(staff_unread=True)
        if assignee := p.get("assignee"):
            qs = qs.filter(assignee_email="" if assignee == "none" else assignee.lower())
        if q := (p.get("q") or "").strip():
            digits = q.upper().removeprefix("SUP-")
            match = Q(subject__icontains=q) | Q(organization__jira_name__icontains=q)
            match |= Q(organization__local_name__icontains=q)
            if digits.isdigit():
                match |= Q(number=int(digits))
            qs = qs.filter(match)
        return qs

    def list(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        return self.get_paginated_response([_ticket(t) for t in page])

    def retrieve(self, request, *args, **kwargs):
        ticket = self.get_object()
        # Opening a ticket is what marks it seen — but only for someone who
        # can act on it. A read-only viewer does not clear the flag.
        if getattr(request.user, "is_admin", False):
            services.mark_seen(ticket, by_staff=True)
        return Response(_ticket(ticket, detail=True))

    def create(self, request, *args, **kwargs):
        """Open a ticket on a customer's behalf."""
        org = Organization.objects.filter(pk=request.data.get("organization") or None).first()
        if org is None:
            return Response({"detail": "Choose the customer this ticket is for."}, status=400)
        try:
            ticket = services.open_ticket(
                org,
                _actor(request),
                subject=request.data.get("subject"),
                description=request.data.get("description"),
                priority=request.data.get("priority") or TicketPriority.NORMAL,
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_ticket(self._fresh(ticket), detail=True), status=201)

    def partial_update(self, request, *args, **kwargs):
        try:
            ticket = services.update_ticket(
                self.get_object(),
                _actor(request),
                **{
                    k: request.data.get(k)
                    for k in ("status", "priority", "assignee_email", "subject")
                    if k in request.data
                },
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_ticket(self._fresh(ticket), detail=True))

    def _fresh(self, ticket: Ticket) -> Ticket:
        return self.queryset.get(pk=ticket.pk)

    @action(detail=True, methods=["post"])
    def comments(self, request, pk=None):
        """Reply to the customer, or leave an internal note. ``status`` sets
        the ticket's status in the same step (public replies only)."""
        try:
            services.add_comment(
                self.get_object(),
                _actor(request),
                body=request.data.get("body"),
                internal=request.data.get("internal") in (True, "true", "1"),
                status=request.data.get("status") or None,
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_ticket(self._fresh(self.get_object()), detail=True), status=201)

    @action(detail=True, methods=["post"])
    def attachments(self, request, pk=None):
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"detail": "Choose a file to attach."}, status=400)
        try:
            attachment = services.add_attachment(
                self.get_object(),
                _actor(request),
                upload,
                internal=request.data.get("internal") in (True, "true", "1"),
            )
        except services.SupportError as e:
            return _error(e)
        return Response(_attachment(attachment), status=201)

    @action(
        detail=True, methods=["get"], url_path=r"attachments/(?P<attachment_id>[0-9a-fA-F-]{36})"
    )
    def attachment(self, request, pk=None, attachment_id=None):
        found = self.get_object().attachments.filter(pk=attachment_id).first()
        if found is None:
            return Response({"detail": "Not found."}, status=404)
        return attachment_response(found)

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Counts for the queue header and the sidebar."""
        counts = dict(Ticket.objects.values_list("status").annotate(n=Count("id")).order_by())
        active = Ticket.objects.filter(status__in=ACTIVE_STATUSES)
        return Response(
            {
                "by_status": {s: counts.get(s, 0) for s in TicketStatus.values},
                "unread": active.filter(staff_unread=True).count(),
                "urgent": active.filter(priority=TicketPriority.URGENT).count(),
                "unassigned": active.filter(assignee_email="").count(),
            }
        )


class NoticeSerializer(serializers.ModelSerializer):
    organization = serializers.PrimaryKeyRelatedField(queryset=Organization.objects.all())
    organization_name = serializers.CharField(source="organization.display_name", read_only=True)
    is_active = serializers.SerializerMethodField()

    class Meta:
        model = Notice
        fields = [
            "id",
            "organization",
            "organization_name",
            "title",
            "body",
            "severity",
            "published_at",
            "expires_at",
            "created_by_email",
            "created_at",
            "is_active",
        ]
        read_only_fields = ["id", "created_by_email", "created_at"]

    def get_is_active(self, obj):
        now = timezone.now()
        return obj.published_at <= now and (obj.expires_at is None or obj.expires_at > now)

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("The notice needs a title.")
        if len(value) > 200:
            raise serializers.ValidationError("Keep the title under 200 characters.")
        return value

    def validate_severity(self, value):
        if value not in NoticeSeverity.values:
            raise serializers.ValidationError("Unknown severity.")
        return value

    def validate(self, attrs):
        published = attrs.get("published_at") or getattr(self.instance, "published_at", None)
        expires = attrs.get("expires_at", getattr(self.instance, "expires_at", None))
        if expires and published and expires <= published:
            raise serializers.ValidationError({"expires_at": "Must be after the publish time."})
        return attrs


class NoticeViewSet(SoftDeleteDestroyMixin, viewsets.ModelViewSet):
    serializer_class = NoticeSerializer
    pagination_class = None

    def get_queryset(self):
        qs = Notice.objects.select_related("organization")
        if org := self.request.query_params.get("organization"):
            qs = qs.filter(organization_id=org)
        if self.request.query_params.get("active") in ("1", "true"):
            qs = qs.filter(Notice.active_filter())
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by_email=getattr(self.request.user, "email", "") or "")
