from django.db import migrations

from reports.defaults import TICKETS_BODY, TICKETS_BODY_V2


def upgrade(apps, schema_editor):
    """Templates whose Support Tickets section is still exactly the second
    shipped version get the third, which mentions tickets AMS Support
    opened on the customer's behalf. Edited templates are left alone."""
    ReportTemplate = apps.get_model("reports", "ReportTemplate")
    for template in ReportTemplate.objects.filter(deleted_at__isnull=True):
        changed = False
        sections = []
        for section in template.sections or []:
            if section.get("key") == "tickets" and section.get("body") == TICKETS_BODY_V2:
                section = {**section, "body": TICKETS_BODY}
                changed = True
            sections.append(section)
        if changed:
            template.sections = sections
            template.save(update_fields=["sections"])


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0007_report_downloads"),
        ("support", "0001_initial"),
    ]
    operations = [migrations.RunPython(upgrade, migrations.RunPython.noop)]
