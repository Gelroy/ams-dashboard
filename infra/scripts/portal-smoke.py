#!/usr/bin/env python3
"""End-to-end smoke test of the Customer Portal identity layer against a
DEPLOYED non-production environment.

    api/.venv/bin/python infra/scripts/portal-smoke.py --env personal-dev

What it proves, over real HTTPS against real Cognito:
  1. A staff admin can invite a customer user from the dashboard API.
  2. That user's first sign-in walks temporary password → new password →
     authenticator (TOTP) enrolment → tokens, and later sign-ins demand a
     TOTP code.
  3. The customer sees their own organization and nothing else.
  4. A customer token is refused by the staff API, and a staff token by
     the portal API.
  5. The two hostnames expose only their own surface.
  6. Disabling the account cuts off an already-issued token at once.

How: it creates two throwaway identities with random passwords — one
staff admin in the staff pool, and (through the real invite endpoint) one
customer on a synthetic OrgUser — and deletes both Cognito users when it
finishes, pass or fail. The customer's PortalAccount row is left behind
disabled (the product has no delete, by design); the script prints the
one-line run-task command that removes it.

Refuses to run against the prod environment, and uses the same account
guard as deploy.sh (the profile must resolve to the environment's
AWS_ACCOUNT_ID). Passwords are generated in-process, never printed.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import secrets
import ssl
import string
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import boto3

try:  # python.org builds of Python ship without a CA bundle for urllib
    import certifi

    TLS = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    TLS = ssl.create_default_context()


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60, context=TLS) as r:
        return r.read()

REPO = Path(__file__).resolve().parents[2]


def load_env(name: str) -> dict[str, str]:
    path = REPO / "infra" / "environments" / f"{name}.env"
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def totp(secret_b32: str, at: float | None = None) -> str:
    """RFC 6238, SHA-1, 30 s step, 6 digits — what authenticator apps compute."""
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((at or time.time()) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def random_password() -> str:
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(28))
    return f"Aa1-{core}"  # guarantees upper, lower, digit, symbol


class Http:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, *, token: str | None = None, body=None):
        req = urllib.request.Request(self.base + path, method=method)
        req.add_header("Accept", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, data=data, timeout=60, context=TLS) as r:
                raw = r.read()
                status = r.status
                ctype = r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raw = e.read()
            status = e.code
            ctype = e.headers.get("Content-Type", "")
        parsed = None
        if "json" in ctype and raw:
            parsed = json.loads(raw)
        return status, parsed

    def raw(self, path: str, *, token: str | None = None) -> tuple[int, str, bytes]:
        """GET returning the body untouched (for PDFs)."""
        req = urllib.request.Request(self.base + path, method="GET")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=60, context=TLS) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type", ""), e.read()


    def upload(self, path: str, *, token: str, filename: str, data: bytes, fields=None):
        """POST one file as multipart/form-data; returns (status, parsed JSON)."""
        boundary = "smoke" + secrets.token_hex(12)
        parts = []
        for name, value in (fields or {}).items():
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
            + data
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(self.base + path, method="POST", data=b"".join(parts))
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/json")
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(req, timeout=60, context=TLS) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, None


class Smoke:
    def __init__(self):
        self.failures = 0
        self.checks = 0

    def check(self, label: str, ok: bool, detail: str = ""):
        self.checks += 1
        mark = "✓" if ok else "✗"
        if not ok:
            self.failures += 1
        print(f"  {mark} {label}" + (f"  [{detail}]" if detail and not ok else ""))
        return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True)
    args = ap.parse_args()

    env = load_env(args.env)
    if env.get("ENVIRONMENT") == "prod":
        sys.exit("✗ refusing to run the smoke test against prod")
    if env.get("PORTAL_ENABLED") != "true" or not env.get("DOMAIN_NAME"):
        sys.exit("✗ this environment has no portal (PORTAL_ENABLED / DOMAIN_NAME)")

    session = boto3.Session(profile_name=env["AWS_PROFILE"], region_name=env["AWS_REGION"])
    account = session.client("sts").get_caller_identity()["Account"]
    if account != env["AWS_ACCOUNT_ID"]:
        sys.exit(f"✗ profile is account {account}, environment expects {env['AWS_ACCOUNT_ID']}")

    outputs = {
        o["OutputKey"]: o["OutputValue"]
        for o in session.client("cloudformation").describe_stacks(StackName=env["STACK"])[
            "Stacks"
        ][0]["Outputs"]
    }
    staff_pool, portal_pool = outputs["UserPoolId"], outputs["PortalUserPoolId"]
    idp = session.client("cognito-idp")
    dash = Http(f"https://{env['DOMAIN_NAME']}")
    portal = Http(f"https://portal.{env['DOMAIN_NAME']}")
    s = Smoke()

    tag = secrets.token_hex(4)
    staff_email = f"smoke-staff-{tag}@example.com"
    customer_email = f"smoke-customer-{tag}@example.com"
    staff_pw, temp_pw, new_pw = random_password(), random_password(), random_password()
    created_staff = False
    invited_user = None  # (org_id, user_id, original local_email)
    customer_sub = None
    report_ids: list[str] = []
    metrics_key_id = None
    metrics_delivery_ids: list[str] = []
    ticket_ids: list[str] = []
    notice_ids: list[str] = []

    try:
        print(f"→ environment {args.env}: {dash.base} / {portal.base}")

        # ── host split, no credentials ────────────────────────────────
        print("Host split")
        s.check("portal host serves the portal SPA",
                b"AMS Customer Portal" in fetch(portal.base + "/login"))
        s.check("dashboard host serves the dashboard SPA",
                b"AMS Customer Portal" not in fetch(dash.base + "/login"))
        s.check("staff API absent on portal host", portal.call("GET", "/api/organizations/")[0] == 404)
        s.check("Django admin absent on portal host", portal.call("GET", "/admin/login/")[0] == 404)
        s.check("portal API absent on dashboard host", dash.call("GET", "/api/portal/me")[0] == 404)
        s.check("portal API requires a token", portal.call("GET", "/api/portal/me")[0] in (401, 403))
        st, body = portal.call("POST", "/api/portal/auth/login",
                               body={"email": f"nobody-{tag}@example.com", "password": "x"})
        s.check("unknown user gets a generic 401",
                st == 401 and body == {"detail": "Incorrect email or password."}, f"{st} {body}")

        # ── throwaway staff admin ─────────────────────────────────────
        print("Staff side")
        idp.admin_create_user(
            UserPoolId=staff_pool, Username=staff_email, MessageAction="SUPPRESS",
            UserAttributes=[{"Name": "email", "Value": staff_email},
                            {"Name": "email_verified", "Value": "true"}],
        )
        created_staff = True
        idp.admin_set_user_password(UserPoolId=staff_pool, Username=staff_email,
                                    Password=staff_pw, Permanent=True)
        idp.admin_add_user_to_group(UserPoolId=staff_pool, Username=staff_email, GroupName="admin")
        st, body = dash.call("POST", "/api/auth/login",
                             body={"username": staff_email, "password": staff_pw})
        if not s.check("staff admin signs in", st == 200 and "id_token" in (body or {}), f"{st}"):
            return 1
        staff_token = body["id_token"]

        st, orgs = dash.call("GET", "/api/organizations/", token=staff_token)
        orgs = [o for o in (orgs or {}).get("results", []) if o["jira_org_id"].startswith("synthetic-")]
        if not s.check("synthetic organizations are present", st == 200 and len(orgs) >= 2):
            return 1
        org, other_org = orgs[0], orgs[1]

        st, users = dash.call("GET", f"/api/organizations/{org['id']}/users/", token=staff_token)
        candidates = [u for u in users["results"] if u["portal_account"] is None]
        if not s.check("an uninvited synthetic user exists", bool(candidates)):
            return 1
        user = candidates[0]
        base = f"/api/organizations/{org['id']}/users/{user['id']}"

        # Point the synthetic user at the throwaway address, then invite.
        dash.call("PATCH", base + "/", token=staff_token, body={"local_email": customer_email})
        invited_user = (org["id"], user["id"], user["local_email"])
        st, body = dash.call("POST", base + "/portal-invite/", token=staff_token)
        s.check("invite succeeds", st == 200 and body["portal_account"]["status"] == "invited",
                f"{st} {body}")
        st, body = dash.call("POST", base + "/portal-invite/", token=staff_token)
        s.check("second invite is refused (409)", st == 409, f"{st}")

        # We cannot read the invitation email, so set a known temporary
        # password; the user is still in FORCE_CHANGE_PASSWORD.
        idp.admin_set_user_password(UserPoolId=portal_pool, Username=customer_email,
                                    Password=temp_pw, Permanent=False)
        customer_sub = next(
            a["Value"] for a in idp.admin_get_user(
                UserPoolId=portal_pool, Username=customer_email)["UserAttributes"]
            if a["Name"] == "sub")

        # ── first sign-in ─────────────────────────────────────────────
        print("Customer first sign-in")
        st, step = portal.call("POST", "/api/portal/auth/login",
                               body={"email": customer_email, "password": temp_pw})
        s.check("temporary password → NEW_PASSWORD_REQUIRED",
                st == 200 and step.get("challenge") == "NEW_PASSWORD_REQUIRED", f"{st} {step}")
        st, step = portal.call("POST", "/api/portal/auth/new-password", body={
            "session": step["session"], "username": step["username"],
            "email": customer_email, "new_password": new_pw})
        s.check("new password → MFA_SETUP with a secret",
                st == 200 and step.get("challenge") == "MFA_SETUP" and step.get("secret_code")
                and step.get("otpauth_uri", "").startswith("otpauth://totp/"), f"{st}")
        secret = step["secret_code"]
        st, bad = portal.call("POST", "/api/portal/auth/mfa/setup", body={
            "session": step["session"], "username": step["username"], "code": "000000"})
        s.check("wrong enrolment code is refused", st == 400 and "id_token" not in (bad or {}), f"{st}")
        # A failed verify consumes the session: begin again as the user would.
        st, step = portal.call("POST", "/api/portal/auth/login",
                               body={"email": customer_email, "password": new_pw})
        s.check("sign-in still demands MFA setup",
                st == 200 and step.get("challenge") == "MFA_SETUP", f"{st} {step}")
        secret = step["secret_code"]
        st, tokens = portal.call("POST", "/api/portal/auth/mfa/setup", body={
            "session": step["session"], "username": step["username"], "code": totp(secret)})
        if not s.check("correct code → tokens", st == 200 and "id_token" in (tokens or {}),
                       f"{st} {tokens}"):
            return 1
        cust_token = tokens["id_token"]

        # ── scope ─────────────────────────────────────────────────────
        print("Tenant scope")
        st, me = portal.call("GET", "/api/portal/me", token=cust_token)
        s.check("me → own organization",
                st == 200 and me["organization"]["id"] == org["id"] and me["email"] == customer_email,
                f"{st} {me}")
        st, home = portal.call("GET", f"/api/portal/home?organization={other_org['id']}",
                               token=cust_token)
        s.check("home ignores a supplied organization id",
                st == 200 and home["organization"]["id"] == org["id"], f"{st}")
        st, users = dash.call("GET", f"/api/organizations/{org['id']}/users/", token=staff_token)
        mine = next(u for u in users["results"] if u["id"] == user["id"])
        s.check("dashboard shows the account as active",
                mine["portal_account"]["status"] == "active")

        print("Pool separation")
        for path in ("/api/organizations/", f"/api/organizations/{org['id']}/users/",
                     f"/api/organizations/{other_org['id']}/", "/api/staff/", "/api/me/"):
            s.check(f"customer token refused: {path.split('/')[2]} …",
                    dash.call("GET", path, token=cust_token)[0] == 401)
        s.check("customer token cannot invite",
                dash.call("POST", base + "/portal-resend/", token=cust_token)[0] == 401)
        s.check("staff token refused by portal API",
                portal.call("GET", "/api/portal/me", token=staff_token)[0] == 401)
        s.check("access token refused by portal API",
                portal.call("GET", "/api/portal/me", token=tokens["access_token"])[0] == 401)

        # ── reports and documents ─────────────────────────────────────
        # Uses months far in the past so it never collides with a real
        # report; everything created here is deleted in Cleanup.
        print("Reports and documents")
        marker = "[[Ticket summary: to be written before approval]]"

        def draft_for(organization: dict, period: str) -> dict | None:
            body = {"organization": organization["id"], "period": period}
            st, report = dash.call("POST", "/api/reports/", token=staff_token, body=body)
            if st == 409:  # left over from an interrupted run
                _, old = dash.call(
                    "GET", f"/api/reports/?organization={organization['id']}&period={period}",
                    token=staff_token)
                for r in old or []:
                    dash.call("DELETE", f"/api/reports/{r['id']}/", token=staff_token)
                st, report = dash.call("POST", "/api/reports/", token=staff_token, body=body)
            if st != 201:
                return None
            report_ids.append(report["id"])
            return report

        def approve(report: dict) -> tuple[int, dict | None]:
            sections = [{**x, "body": x["body"].replace(marker, "Smoke test: nothing to report.")}
                        for x in report["sections"]]
            dash.call("PATCH", f"/api/reports/{report['id']}/", token=staff_token,
                      body={"title": report["title"], "sections": sections})
            return dash.call("POST", f"/api/reports/{report['id']}/approve/", token=staff_token)

        mine = draft_for(org, "2020-01")
        if not s.check("staff generates a draft from the template",
                       bool(mine) and mine["status"] == "draft" and len(mine["sections"]) >= 1):
            return 1
        s.check("draft has the customer's name filled in",
                org["display_name"] in mine["sections"][0]["body"])
        st, ctype, pdf = dash.raw(f"/api/reports/{mine['id']}/pdf/", token=staff_token)
        s.check("staff can preview the draft as a PDF",
                st == 200 and "pdf" in ctype and pdf.startswith(b"%PDF"), f"{st} {ctype}")
        st, docs = portal.call("GET", "/api/portal/documents", token=cust_token)
        s.check("draft is not listed in the portal",
                st == 200 and mine["id"] not in [d["id"] for d in docs], f"{st}")
        s.check("draft cannot be downloaded by id",
                portal.raw(f"/api/portal/documents/{mine['id']}/download", token=cust_token)[0] == 404)
        if marker in "".join(x["body"] for x in mine["sections"]):
            st, _ = dash.call("POST", f"/api/reports/{mine['id']}/approve/", token=staff_token)
            s.check("approval is refused while the ticket summary is unwritten", st == 409, f"{st}")
        st, done = approve(mine)
        s.check("approve publishes the report",
                st == 200 and done["status"] == "approved" and done["pdf_size"] > 0, f"{st} {done}")
        s.check("no email actually leaves a synthetic environment",
                all(n["status"] != "sent" for n in (done or {}).get("notifications", [])))
        st, _ = dash.call("PATCH", f"/api/reports/{mine['id']}/", token=staff_token,
                          body={"title": "changed"})
        s.check("approved report can no longer be edited", st == 409, f"{st}")

        theirs = draft_for(other_org, "2020-01")
        st, _ = approve(theirs) if theirs else (0, None)
        s.check("a second customer's report is approved too", st == 200, f"{st}")

        st, docs = portal.call("GET", "/api/portal/documents", token=cust_token)
        ids = [d["id"] for d in docs or []]
        s.check("customer sees their approved report", st == 200 and mine["id"] in ids, f"{st}")
        s.check("customer does not see the other customer's report",
                bool(theirs) and theirs["id"] not in ids)
        st, ctype, pdf = portal.raw(f"/api/portal/documents/{mine['id']}/download", token=cust_token)
        s.check("customer downloads their PDF",
                st == 200 and "pdf" in ctype and pdf.startswith(b"%PDF")
                and len(pdf) == done["pdf_size"], f"{st} {ctype} {len(pdf)}")
        st, seen = dash.call("GET", f"/api/reports/{mine['id']}/", token=staff_token)
        s.check("staff see that the customer opened the report",
                st == 200 and [d["email"] for d in seen["downloads"]] == [customer_email]
                and seen["downloads"][0]["count"] == 1, f"{st} {seen.get('downloads')}")
        if theirs:
            s.check("other customer's PDF is not downloadable by id",
                    portal.raw(f"/api/portal/documents/{theirs['id']}/download",
                               token=cust_token)[0] == 404)
        s.check("customer token refused by the staff report API",
                dash.raw(f"/api/reports/{mine['id']}/pdf/", token=cust_token)[0] == 401)
        if theirs:
            st, other = dash.call("GET", f"/api/reports/{theirs['id']}/", token=staff_token)
            s.check("a refused download leaves no trail on the other customer's report",
                    st == 200 and other["downloads"] == [], f"{st}")
        s.check("documents need a token",
                portal.raw(f"/api/portal/documents/{mine['id']}/download")[0] == 401)
        st, _ = dash.call("DELETE", f"/api/reports/{mine['id']}/", token=staff_token)
        s.check("deleting the report removes it from the portal",
                st == 204 and portal.raw(f"/api/portal/documents/{mine['id']}/download",
                                         token=cust_token)[0] == 404, f"{st}")

        # ── ticket activity ───────────────────────────────────────────
        # Read-only: the synthetic tickets come from seed_synthetic_reports.
        print("Ticket activity")
        today = datetime.date.today()
        last_month = (today.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
        # The synthetic tickets cover the months before the seed last ran,
        # which is not always last month: look back a few.
        synced, month = [], today.replace(day=1)
        for _ in range(4):
            month = (month - datetime.timedelta(days=1)).replace(day=1)
            st, overview = dash.call(
                "GET", f"/api/reports/overview/?period={month:%Y-%m}", token=staff_token)
            synced = [r for r in (overview or {}).get("rows", []) if r.get("tickets_synced")]
            if st != 200 or len(synced) >= 2:
                break
        s.check("a recent month's tickets are in for the synthetic customers",
                st == 200 and len(synced) >= 2, f"{st} {len(synced)} synced")
        st, ref = dash.call("GET", "/api/report-templates/tags/", token=staff_token)
        s.check("ticket tags are in the template reference",
                st == 200 and any(t["tag"] == "tickets.month.opened" for t in ref["tags"]))
        st, templates = dash.call("GET", "/api/report-templates/", token=staff_token)
        default = next((t for t in templates or [] if t["is_default"]), None)
        s.check("the default template prints the month's tickets",
                bool(default) and "tickets.month.resolvedList" in json.dumps(default["sections"]))
        # The AI summary. This 2020 report is approved and has no synced
        # tickets, so asking is a 409 whether or not a key is configured:
        # the smoke test never spends money.
        st, detail = dash.call("GET", f"/api/reports/{theirs['id']}/", token=staff_token)
        s.check("report detail says whether an AI summary can be written",
                st == 200 and detail.get("can_write_ai_summary") is False
                and "ai_summary" in detail, f"{st}")
        st, _ = dash.call("POST", f"/api/reports/{theirs['id']}/ai-summary/", token=staff_token)
        s.check("no AI call for an approved report", st == 409, f"{st}")
        s.check("a customer token cannot ask for an AI summary",
                dash.raw(f"/api/reports/{theirs['id']}/ai-summary/", token=cust_token)[0] == 401)
        s.check("a customer token cannot read the ticket overview",
                dash.raw(f"/api/reports/overview/?period={last_month}", token=cust_token)[0] == 401)

        # ── tickets and notices ───────────────────────────────────────
        # A customer raises a ticket, staff answer, a file makes a real S3
        # round trip, and none of it is reachable from another customer.
        # Everything created is named smoke-… and removed in Cleanup.
        print("Tickets and notices")
        T, ST = "/api/portal/tickets", "/api/support-tickets/"
        st, mine_t = portal.call("POST", T, token=cust_token, body={
            "subject": f"smoke-ticket-{tag}", "description": "Smoke test ticket.",
            "priority": "high", "organization": other_org["id"]})
        if not s.check("customer opens a ticket", st == 201 and mine_t["key"].startswith("SUP-"),
                       f"{st} {mine_t}"):
            return 1
        ticket_ids.append(mine_t["id"])
        st, queue = dash.call("GET", ST + f"?q=smoke-ticket-{tag}", token=staff_token)
        row = (queue or {}).get("results", [{}])[0] if st == 200 else {}
        s.check("it is filed under the customer's own organization and lands in the queue",
                row.get("organization") == org["id"] and row.get("unread") is True, f"{st} {row}")
        surl = f"{ST}{mine_t['id']}/"
        st, _ = dash.call("POST", surl + "comments/", token=staff_token,
                          body={"body": "smoke public reply", "status": "pending"})
        st2, _ = dash.call("POST", surl + "comments/", token=staff_token,
                           body={"body": "smoke INTERNAL note", "internal": True})
        s.check("staff reply and leave an internal note", st == 201 and st2 == 201, f"{st} {st2}")
        st, seen_t = portal.call("GET", f"{T}/{mine_t['id']}", token=cust_token)
        text = json.dumps(seen_t)
        s.check("customer sees the reply, from AMS Support, and the new status",
                st == 200 and "smoke public reply" in text and "AMS Support" in text
                and seen_t["status_label"] == "Waiting for your reply", f"{st}")
        s.check("customer never sees the internal note or a staff address",
                "INTERNAL" not in text and "is_internal" not in text and staff_email not in text)

        payload = b"%PDF-1.4 smoke attachment " + tag.encode()
        st, up = portal.upload(f"{T}/{mine_t['id']}/attachments", token=cust_token,
                               filename="smoke.pdf", data=payload)
        s.check("customer attaches a file", st == 201 and up["filename"] == "smoke.pdf",
                f"{st} {up}")
        if st == 201:
            st, ctype, got = dash.raw(f"{surl}attachments/{up['id']}/", token=staff_token)
            s.check("staff download the same bytes back from storage",
                    st == 200 and got == payload and "pdf" in ctype, f"{st} {ctype} {len(got)}")
        st, hidden = dash.upload(surl + "attachments/", token=staff_token, filename="internal.txt",
                                 data=b"staff only", fields={"internal": "true"})
        s.check("an internal file is not downloadable by the customer",
                st == 201 and portal.raw(f"{T}/{mine_t['id']}/attachments/{hidden['id']}",
                                         token=cust_token)[0] == 404, f"{st}")
        st, bad = portal.upload(f"{T}/{mine_t['id']}/attachments", token=cust_token,
                                filename="page.html", data=b"<script>alert(1)</script>")
        s.check("a web page is refused as an attachment", st == 400, f"{st} {bad}")

        st, theirs_t = dash.call("POST", ST, token=staff_token, body={
            "organization": other_org["id"], "subject": f"smoke-ticket-other-{tag}",
            "description": "Belongs to another customer."})
        if st == 201:
            ticket_ids.append(theirs_t["id"])
        s.check("another customer's ticket cannot be read or replied to",
                st == 201
                and portal.call("GET", f"{T}/{theirs_t['id']}", token=cust_token)[0] == 404
                and portal.call("POST", f"{T}/{theirs_t['id']}/comments", token=cust_token,
                                body={"body": "x"})[0] == 404, f"{st}")
        st, listed = portal.call("GET", T, token=cust_token)
        s.check("the customer's list holds only their own ticket",
                st == 200 and mine_t["id"] in [t["id"] for t in listed]
                and (theirs_t or {}).get("id") not in [t["id"] for t in listed], f"{st}")
        s.check("the staff queue refuses a customer token",
                dash.call("GET", ST, token=cust_token)[0] == 401
                and dash.call("GET", surl, token=cust_token)[0] == 401)
        s.check("each ticket API exists only on its own hostname",
                dash.call("GET", T, token=cust_token)[0] == 404
                and portal.call("GET", ST, token=staff_token)[0] == 404)
        st, done_t = portal.call("POST", f"{T}/{mine_t['id']}/resolve", token=cust_token)
        s.check("customer marks the ticket as fixed",
                st == 200 and done_t["status"] == "resolved", f"{st}")

        # Ticket emails. Whether anything is really sent depends on the
        # environment (PORTAL_EMAIL_FROM); the trail is recorded either way.
        st, trail_t = dash.call("GET", surl, token=staff_token)
        trail = (trail_t or {}).get("notifications") or []
        to_customer = [n for n in trail if n["audience"] == "customer"]
        s.check("the public reply was announced to the customer, once, and only to them",
                st == 200 and [(n["email"], n["reason"]) for n in to_customer] == [(customer_email, "reply")]
                and to_customer[0]["status"] in ("logged", "sent"),
                f"{st} {[(n['audience'], n['reason'], n['status']) for n in trail]}")
        # The smoke customer is made up. Where real sending is on, the
        # allow list (PORTAL_EMAIL_ALLOW) has to hold their email back.
        s.check("no ticket email actually leaves for the made-up customer",
                bool(to_customer) and all(n["status"] != "sent" for n in to_customer),
                f"{[(n['status'], n['detail']) for n in to_customer]}")
        st, other_trail = dash.call("GET", f"{ST}{(theirs_t or {}).get('id')}/", token=staff_token)
        s.check("another customer's ticket was not announced to this customer",
                st == 200
                and customer_email not in json.dumps((other_trail or {}).get("notifications")),
                f"{st}")
        st, seen_t = portal.call("GET", f"{T}/{mine_t['id']}", token=cust_token)
        s.check("the customer cannot see who was emailed",
                st == 200 and "notifications" not in seen_t, f"{st}")

        made_notices = []
        for target, label in ((org, "mine"), (other_org, "other")):
            st, n = dash.call("POST", "/api/notices/", token=staff_token, body={
                "organization": target["id"], "title": f"smoke-notice-{label}-{tag}",
                "severity": "warning"})
            if st == 201:
                notice_ids.append(n["id"])
                made_notices.append(n["title"])
        st, notices = portal.call("GET", "/api/portal/notices", token=cust_token)
        titles = [n["title"] for n in notices or []]
        s.check("customer sees a notice posted to them and not another customer's",
                st == 200 and len(made_notices) == 2 and f"smoke-notice-mine-{tag}" in titles
                and f"smoke-notice-other-{tag}" not in titles, f"{st} {titles}")

        # ── unattended metrics delivery ───────────────────────────────
        # A machine key may deliver metrics and do nothing else. Uses a
        # month far in the past; the delivery and the key are removed in
        # Cleanup.
        print("Unattended metrics delivery")
        ingest = "/api/report-metrics/ingest"
        one = {"customer": org["jira_org_id"], "period": "2020-02",
               "metrics": {"availability": {"percent": 99.9}}}
        st, made = dash.call("POST", "/api/report-metrics-keys/", token=staff_token,
                             body={"name": f"smoke-key-{tag}"})
        machine_key = (made or {}).get("key", "")
        if not s.check("admin creates a delivery key, shown once",
                       st == 201 and machine_key.startswith("amsm_"), f"{st}"):
            return 1
        metrics_key_id = made["id"]
        st, listed = dash.call("GET", "/api/report-metrics-keys/", token=staff_token)
        s.check("the key is never listed again",
                st == 200 and machine_key not in json.dumps(listed))
        st, out = dash.call("POST", ingest, token=machine_key, body=one)
        s.check("the key delivers a month of metrics",
                st == 200 and out["accepted"] == 1 and out["rejected"] == 0, f"{st} {out}")
        st, stored = dash.call(
            "GET", f"/api/report-metrics/?organization={org['id']}&period=2020-02",
            token=staff_token)
        metrics_delivery_ids.extend(d["id"] for d in stored or [])
        s.check("the delivery is stored against that customer and key",
                st == 200 and len(stored) == 1
                and stored[0]["delivered_by"] == f"key:smoke-key-{tag}"
                and stored[0]["payload"] == one["metrics"], f"{st} {stored}")
        st, out = dash.call("POST", ingest, token=machine_key,
                            body={**one, "customer": "no-such-customer"})
        s.check("an unknown customer fails the request", st == 422, f"{st} {out}")
        s.check("the key opens no staff API",
                all(dash.call("GET", path, token=machine_key)[0] == 401
                    for path in ("/api/reports/", "/api/report-metrics/",
                                 "/api/report-metrics-keys/", "/api/organizations/")))
        s.check("the key opens nothing on the portal",
                portal.call("GET", "/api/portal/documents", token=machine_key)[0] == 401
                and portal.call("POST", ingest, token=machine_key, body=one)[0] == 404)
        s.check("delivery needs a key: none, staff and customer tokens are refused",
                all(dash.call("POST", ingest, token=t, body=one)[0] == 401
                    for t in (None, staff_token, cust_token)))
        st, _ = dash.call("DELETE", f"/api/report-metrics-keys/{metrics_key_id}/",
                          token=staff_token)
        s.check("a revoked key stops working at once",
                st == 204 and dash.call("POST", ingest, token=machine_key, body=one)[0] == 401,
                f"{st}")

        # ── returning sign-in ─────────────────────────────────────────
        print("Returning sign-in")
        st, step = portal.call("POST", "/api/portal/auth/login",
                               body={"email": customer_email, "password": new_pw})
        s.check("password alone is not enough (SOFTWARE_TOKEN_MFA)",
                st == 200 and step.get("challenge") == "SOFTWARE_TOKEN_MFA"
                and "id_token" not in step, f"{st} {step}")
        # Cognito refuses to accept the same TOTP code twice; wait for the next step.
        wait = 30 - (time.time() % 30) + 1
        print(f"    (waiting {wait:.0f}s for the next TOTP window)")
        time.sleep(wait)
        st, tokens2 = portal.call("POST", "/api/portal/auth/mfa/verify", body={
            "session": step["session"], "username": step["username"], "code": totp(secret)})
        s.check("TOTP code → tokens", st == 200 and "id_token" in (tokens2 or {}), f"{st} {tokens2}")
        st, refreshed = portal.call("POST", "/api/portal/auth/refresh",
                                    body={"refresh_token": tokens["refresh_token"]})
        s.check("refresh token mints a new id token", st == 200 and "id_token" in (refreshed or {}))

        # ── revocation ────────────────────────────────────────────────
        print("Revocation")
        st, body = dash.call("POST", base + "/portal-disable/", token=staff_token)
        s.check("disable succeeds", st == 200 and body["portal_account"]["status"] == "disabled")
        s.check("already-issued token is refused immediately",
                portal.call("GET", "/api/portal/me", token=cust_token)[0] == 401)
        st, _ = portal.call("POST", "/api/portal/auth/refresh",
                            body={"refresh_token": tokens["refresh_token"]})
        s.check("refresh token no longer works", st in (401, 403), f"{st}")
        st, _ = portal.call("POST", "/api/portal/auth/login",
                            body={"email": customer_email, "password": new_pw})
        s.check("disabled user cannot sign in", st == 401, f"{st}")

    finally:
        print("Cleanup")
        if invited_user:
            org_id, user_id, original = invited_user
            try:
                # Restore the synthetic user's email override. The PortalAccount
                # row stays (disabled) — see the note printed below.
                st, body = dash.call("POST", "/api/auth/login",
                                     body={"username": staff_email, "password": staff_pw})
                if st == 200:
                    dash.call("PATCH", f"/api/organizations/{org_id}/users/{user_id}/",
                              token=body["id_token"], body={"local_email": original})
                    for report_id in report_ids:
                        dash.call("DELETE", f"/api/reports/{report_id}/", token=body["id_token"])
                    if report_ids:
                        print(f"  ✓ deleted {len(report_ids)} throwaway report(s)")
                    for ticket_id in ticket_ids:
                        dash.call("DELETE", f"/api/support-tickets/{ticket_id}/",
                                  token=body["id_token"])
                    for notice_id in notice_ids:
                        dash.call("DELETE", f"/api/notices/{notice_id}/", token=body["id_token"])
                    if ticket_ids or notice_ids:
                        print(f"  ✓ removed {len(ticket_ids)} throwaway ticket(s) and "
                              f"{len(notice_ids)} notice(s)")
                    for delivery_id in metrics_delivery_ids:
                        dash.call("DELETE", f"/api/report-metrics/{delivery_id}/",
                                  token=body["id_token"])
                    if metrics_key_id:  # a no-op when the run already revoked it
                        dash.call("DELETE", f"/api/report-metrics-keys/{metrics_key_id}/",
                                  token=body["id_token"])
                        print("  ✓ removed the throwaway metrics delivery and revoked its key")
            except Exception as e:  # noqa: BLE001
                print(f"  ! could not restore the synthetic user's email: {e}")
        for pool, username, label in ((portal_pool, customer_email, "customer"),
                                      (staff_pool, staff_email, "staff")):
            if label == "staff" and not created_staff:
                continue
            try:
                idp.admin_delete_user(UserPoolId=pool, Username=username)
                print(f"  ✓ deleted throwaway {label} Cognito user")
            except idp.exceptions.UserNotFoundException:
                pass
            except Exception as e:  # noqa: BLE001
                print(f"  ! could not delete {label} user {username}: {e}")
        if customer_sub:
            print("  · a disabled PortalAccount row for the throwaway customer remains;")
            print("    remove it with:  infra/scripts/run-task.sh --env "
                  f"{args.env} portal_prune_smoke")

    print(f"\n{s.checks - s.failures}/{s.checks} checks passed")
    return 1 if s.failures else 0


if __name__ == "__main__":
    sys.exit(main())
