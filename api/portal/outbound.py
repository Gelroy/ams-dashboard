"""One rule shared by everything that emails people outside the company.

PORTAL_EMAIL_ALLOW is a safety catch for environments whose users are not
real: when it lists addresses, only those are ever sent to. Everyone else
is recorded as "not sent", exactly as in log mode. Empty (the default)
means no restriction, which is what a real environment wants.

The stack applies the same list to the API's permission to send, so a bug
here still cannot reach anyone else (infra_stack.py, ``portal_email_allow``).
"""

from __future__ import annotations

from django.conf import settings

HELD_BACK = "Not sent: this environment only emails the addresses in PORTAL_EMAIL_ALLOW."


def held_back(address: str) -> str:
    """Why this environment will not send to ``address``; "" when it may."""
    allowed = settings.PORTAL_EMAIL_ALLOW
    if allowed and address.strip().lower() not in allowed:
        return HELD_BACK
    return ""
