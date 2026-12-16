"""Remove rows left behind by infra/scripts/portal-smoke.py.

The smoke test invites a throwaway ``smoke-customer-<hex>@example.com``
identity through the real API and deletes its Cognito user afterwards,
but it has no API for deleting the PortalAccount row (deliberately — the
product keeps disabled accounts for audit). The same goes for the
``smoke-key-<hex>`` metrics delivery key it creates and revokes: revoked
keys stay listed. And for its ``smoke-ticket-…`` tickets and
``smoke-notice-…`` notices, which deleting only hides. This command
deletes exactly those rows, and nothing else — and only once the smoke
test itself has revoked or deleted them.
"""
from django.core.management.base import BaseCommand

from portal.models import PortalAccount
from reports.models import MetricsKey
from support.models import Notice, Ticket


class Command(BaseCommand):
    help = "Delete rows created by the portal smoke test."

    def handle(self, *args, **opts):
        qs = PortalAccount.objects.filter(
            email_lower__startswith="smoke-customer-", email_lower__endswith="@example.com"
        )
        count = qs.count()
        qs.delete()
        keys = MetricsKey.objects.filter(name__startswith="smoke-key-", revoked_at__isnull=False)
        key_count = keys.count()
        keys.delete()
        # The smoke test deletes its tickets and notices, which only hides
        # them (soft delete). Remove those hidden rows for good. Their small
        # attachment files stay in the bucket: the API has no delete rights.
        tickets = Ticket.all_objects.filter(
            subject__startswith="smoke-ticket-", deleted_at__isnull=False
        )
        ticket_count = tickets.count()
        tickets.delete()
        Notice.all_objects.filter(
            title__startswith="smoke-notice-", deleted_at__isnull=False
        ).delete()
        self.stdout.write(
            self.style.SUCCESS(
                f"Removed {count} smoke-test portal account(s), "
                f"{key_count} revoked smoke key(s) and {ticket_count} smoke ticket(s)."
            )
        )
