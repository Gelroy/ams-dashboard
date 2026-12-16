"""AMS Dashboard — CDK stack.

Provisions everything the AWS admin needs from a single ``cdk deploy``:

  - Aurora Postgres Serverless v2 (private subnets)
  - Secrets Manager: Django SECRET_KEY (auto-generated) + JIRA creds (admin
    fills in JIRA_URL / JIRA_EMAIL / JIRA_TOKEN values)
  - Cognito user pool + app client
  - Internal ALB (HTTPS if acm_cert_arn supplied, else HTTP for first-deploy
    validation)
  - Fargate cluster + API service (the multi-stage Docker image is built by
    CDK from the repo Dockerfile and pushed to ECR)
  - Scheduled Fargate tasks for the three JIRA sync workers
  - A migration TaskDefinition the admin runs once per deploy

Required context (set in cdk.json or via -c flags):
  - vpc_id                  : the existing shared VPC ID, OR
  - create_vpc=true         : have this stack provision a new VPC (2 AZs,
                              public + private subnets, no NAT gateway by
                              default — Fargate tasks run in public subnets
                              with assign_public_ip=True). Mutually exclusive
                              with vpc_id. Intended for deploys into a fresh
                              sub account that has no existing VPC infra.

Optional context:
  - nat_gateways            : with create_vpc=true, number of NAT gateways
                              (default 0 — tasks run in public subnets, ~$0/mo
                              on the VPC itself; set 1 for ~$33/mo NAT or 2
                              for HA NAT ~$66/mo, which moves tasks back to
                              private subnets).
  - public_alb=true         : make the ALB internet-facing (default false:
                              internal). Combine with -c acm_cert_arn=… to
                              serve HTTPS at a real domain. Without a cert,
                              the public ALB serves plain HTTP — only suitable
                              for short-lived smoke tests; logins go over the
                              wire in plaintext otherwise.
  - acm_cert_arn            : ACM cert in the same region for the ALB. If
                              empty, the ALB serves plain HTTP — fine for
                              initial smoke-testing on the corporate network.
  - private_subnet_ids      : comma-separated list of subnet IDs (e.g.
                              'subnet-aaa,subnet-bbb'). Required when the
                              VPC's subnets don't carry CDK's
                              aws-cdk:subnet-type tag (typical for VPCs
                              managed outside CDK). Must include ≥2 subnets
                              in different AZs for ALB high-availability.
  - availability_zones      : comma-separated AZs matching the subnets,
                              same order (e.g. 'us-west-2a,us-west-2b').
                              Required when private_subnet_ids is set.
  - add_vpc_endpoints       : 'true' (default 'false'). When the VPC has
                              no NAT/IGW egress, set this to create the
                              interface endpoints the Fargate tasks need
                              (Secrets Manager, ECR API, ECR Docker,
                              CloudWatch Logs) plus the S3 gateway
                              endpoint. Costs ~$56/mo across 2 AZs.
  - vpc_cidr                : VPC CIDR (e.g. '172.31.0.0/16'). Required
                              alongside add_vpc_endpoints=true so the
                              endpoint security group can scope its
                              ingress rule to the VPC's address space.
  - private_route_table_ids : comma-separated route table IDs, same order
                              as private_subnet_ids. Required alongside
                              add_vpc_endpoints=true — the S3 gateway
                              endpoint needs to add its route to the
                              subnets' route table(s). If all the chosen
                              subnets use the VPC's main route table,
                              repeat its ID once per subnet.
  - environment             : 'prod', 'staging', etc. Defaults to 'prod'.
                              Applied as a stack-level tag.
  - tags                    : JSON object of additional tags to apply
                              stack-wide, e.g.
                              -c tags='{"CostCenter":"4321","Owner":"AMS-IT"}'
  - domain_name             : public hostname for the dashboard, e.g.
                              'ams-dev.example.com'. Together with
                              hosted_zone_id + hosted_zone_name the stack
                              issues a DNS-validated ACM certificate (apex +
                              wildcard, so later hostnames such as
                              portal.<domain_name> share it) and creates the
                              Route53 alias record pointing at the ALB.
                              Implies HTTPS; combine with public_alb=true.
                              Ignored for the cert when acm_cert_arn is set.
  - hosted_zone_id          : Route53 hosted zone ID that owns domain_name.
  - hosted_zone_name        : that zone's name, e.g. 'example.com'.
  - jira_sync_enabled       : 'true' (default) / 'false'. When false the
                              three scheduled JIRA sync tasks are not
                              created. Use this for synthetic-data
                              environments that must never contact the
                              real JIRA tenant.
  - stack_name              : (read by app.py) CloudFormation stack name,
                              default 'AmsDashboardStack'.
  - aurora_auto_pause_minutes : 0 (default) keeps the 0.5 ACU floor. Any
                              value 5–1440 sets the minimum to 0 ACU and
                              lets Aurora pause the cluster after that many
                              idle minutes (~$0 while paused; first query
                              after a pause waits ~15 s). Cost lever for
                              dev environments; leave 0 for prod.
  - api_desired_count       : number of API tasks (default 1). 0 stops the
                              API entirely (ALB keeps billing) — a cheap
                              way to park a dev environment for weeks.
  - portal_enabled          : 'true' creates the Customer Portal identity
                              layer: a second, separate Cognito user pool
                              for customers (mandatory TOTP MFA, no
                              self-signup), its app client, the IAM grant
                              the API needs to invite users, and — when
                              domain_name is set — the portal.<domain_name>
                              alias record. Default false.
  - portal_staff_email_domains : comma-separated domains that may never be
                              invited as customers (default 'imt.ca').
  - portal_email_from       : sender address for customer emails ("your
                              report is ready"). When set, the API sends
                              through Amazon SES from this address and may
                              call ses:SendEmail only with it as the
                              sender; the address or its domain must be a
                              verified SES identity in this account.
                              Unset (default): nothing is sent — intended
                              recipients are only recorded. Ticket emails
                              (below) use the same sender and switch.
  - portal_email_allow      : comma-separated addresses that are the only
                              ones email may be sent to. For environments
                              whose users are made up: the app records
                              everyone else as "not sent", and the API's
                              ses:SendEmail permission is limited to these
                              recipients as well. Unset (default): no
                              restriction. Needs portal_email_from.
  - support_notify_emails   : comma-separated staff mailbox(es) told when a
                              customer opens a ticket or replies to an
                              unassigned one. Unset (default): staff are
                              not emailed about tickets. Customers are told
                              about replies either way. Needs
                              portal_enabled.
  - reports_schedule_day    : day of the month (1-28) on which a scheduled
                              task creates last month's draft reports, at
                              09:00 UTC. It only creates drafts that do not
                              exist yet and never approves or emails
                              anything. With jira_sync_enabled it first
                              fetches the month's tickets from JIRA.
                              Unset (default): no schedule —
                              drafts are generated from the Reports screen.
                              Needs portal_enabled.
  - reports_ai_summary      : 'true' lets the API and the monthly draft
                              task ask Claude, through the Anthropic API,
                              to draft the ticket summary of a report.
                              Creates a Secrets Manager secret for the
                              API key, holding the placeholder "unset"
                              until someone puts the real key in; while it
                              says "unset" the feature stays off. Ticket
                              figures and titles are then sent to
                              api.anthropic.com, outside AWS. Default
                              false. Needs portal_enabled.

With portal_enabled the stack also creates the reports bucket: private,
encrypted, TLS-only, versioned. Approved report PDFs are stored there and
are only ever read back by the API, which streams them to a signed-in
customer after checking they belong to that customer's organization.

Per-environment resource names: ``environment`` other than 'prod' is
appended to the Cognito pool name and the CloudWatch log group names
(``ams-dashboard-<env>``, ``/ams-dashboard-<env>/api``) so a second copy of
the stack can live in the same account+region. prod keeps the bare names.

Outputs:
  - ALB DNS name (point your internal DNS CNAME at this)
  - Cognito IDs (UserPoolId, AppClientId) for the runbook
  - Cluster + service names for ``aws ecs run-task`` commands
"""
import json
import re
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import (
    Duration,
    RemovalPolicy,
    aws_applicationautoscaling as appscaling,
    aws_certificatemanager as acm,
    aws_cognito as cognito,
    aws_ec2 as ec2,
    aws_ecr_assets as ecr_assets,
    aws_ecs as ecs,
    aws_ecs_patterns as ecs_patterns,
    aws_elasticloadbalancingv2 as elbv2,
    aws_iam as iam,
    aws_logs as logs,
    aws_rds as rds,
    aws_route53 as route53,
    aws_route53_targets as route53_targets,
    aws_s3 as s3,
    aws_secretsmanager as secretsmanager,
)
from constructs import Construct

REPO_ROOT = Path(__file__).resolve().parents[2]


class AmsDashboardStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs):
        # Synthesizer reads the bootstrap qualifier from context so this stack
        # uses the matching cdk-amsdash01-...-role-* roles created by
        # `cdk bootstrap --qualifier amsdash01`.
        qualifier = scope.node.try_get_context("@aws-cdk/core:bootstrapQualifier")
        if qualifier and "synthesizer" not in kwargs:
            kwargs["synthesizer"] = cdk.DefaultStackSynthesizer(qualifier=qualifier)
        super().__init__(scope, construct_id, **kwargs)

        # ── Context ─────────────────────────────────────────────────────
        vpc_id = self.node.try_get_context("vpc_id")
        create_vpc = str(self.node.try_get_context("create_vpc") or "").lower() == "true"
        if not vpc_id and not create_vpc:
            raise ValueError(
                "Choose a VPC strategy: pass -c vpc_id=vpc-xxx to consume an "
                "existing VPC, or -c create_vpc=true to have this stack "
                "provision a new VPC (2 AZs, 1 NAT gateway, public + private "
                "subnets — suitable for a fresh sub account)."
            )
        if vpc_id and create_vpc:
            raise ValueError(
                "vpc_id and create_vpc=true are mutually exclusive — pick one."
            )
        cert_arn = self.node.try_get_context("acm_cert_arn") or ""
        domain_name = self.node.try_get_context("domain_name") or ""
        hosted_zone_id = self.node.try_get_context("hosted_zone_id") or ""
        hosted_zone_name = self.node.try_get_context("hosted_zone_name") or ""
        if domain_name and not (hosted_zone_id and hosted_zone_name):
            raise ValueError(
                "When -c domain_name=… is set, also pass -c hosted_zone_id=… and "
                "-c hosted_zone_name=… for the Route53 zone that owns it. The "
                "stack validates the ACM certificate and creates the alias "
                "record in that zone."
            )
        if domain_name and not (
            domain_name == hosted_zone_name
            or domain_name.endswith("." + hosted_zone_name)
        ):
            raise ValueError(
                f"domain_name '{domain_name}' is not inside hosted zone "
                f"'{hosted_zone_name}'."
            )
        public_alb = str(self.node.try_get_context("public_alb") or "").lower() == "true"
        # A domain implies HTTPS — either an imported cert or one we issue.
        has_tls = bool(cert_arn or domain_name)
        if public_alb and not has_tls:
            # Refuse a public-on-HTTP deploy by default — logins (passwords +
            # JWTs) would go over the wire unencrypted. Override with
            # -c allow_public_http=true if you really want to.
            allow_public_http = (
                str(self.node.try_get_context("allow_public_http") or "").lower() == "true"
            )
            if not allow_public_http:
                raise ValueError(
                    "Refusing public_alb=true without acm_cert_arn — login traffic would "
                    "be sent over HTTP. Set -c acm_cert_arn=<ACM ARN> to enable HTTPS, "
                    "or -c allow_public_http=true to explicitly accept the risk."
                )
        environment = str(self.node.try_get_context("environment") or "prod")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", environment):
            raise ValueError(
                f"environment '{environment}' must be lowercase letters, digits "
                "and hyphens — it is embedded in resource names."
            )
        # Physical resource *names* must be unique per account+region. prod
        # keeps the historical bare names so the company deployment is
        # untouched; every other environment gets a suffix so a second copy
        # of this stack can coexist alongside it.
        name_suffix = "" if environment == "prod" else f"-{environment}"
        auto_pause_minutes = int(self.node.try_get_context("aurora_auto_pause_minutes") or 0)
        if auto_pause_minutes and not 5 <= auto_pause_minutes <= 1440:
            raise ValueError("aurora_auto_pause_minutes must be 0 (off) or between 5 and 1440.")
        api_desired_count = int(self.node.try_get_context("api_desired_count") or 1)
        # Container Insights v2 publishes ~40-60 custom CloudWatch metrics per
        # cluster (~$8/mo). On by default; `-c container_insights=false` turns
        # it off for dev copies where nobody watches the per-task charts.
        container_insights = (
            str(self.node.try_get_context("container_insights") or "true").lower() != "false"
        )
        portal_enabled = str(self.node.try_get_context("portal_enabled") or "").lower() == "true"
        portal_staff_domains = str(
            self.node.try_get_context("portal_staff_email_domains") or "imt.ca"
        )
        # Customers reach the portal on its own hostname; without a domain
        # the pool still exists but there is no host split.
        portal_host = f"portal.{domain_name}" if (portal_enabled and domain_name) else ""
        portal_email_from = str(self.node.try_get_context("portal_email_from") or "").strip()
        if portal_email_from and not portal_enabled:
            raise ValueError("portal_email_from needs portal_enabled=true.")
        portal_email_allow = [
            e.strip().lower()
            for e in str(self.node.try_get_context("portal_email_allow") or "").split(",")
            if e.strip()
        ]
        if portal_email_allow and not portal_email_from:
            raise ValueError("portal_email_allow needs portal_email_from.")
        for address in portal_email_allow:
            if "@" not in address or " " in address or "*" in address:
                raise ValueError(f"portal_email_allow: '{address}' is not an email address.")
        support_notify_emails = [
            e.strip().lower()
            for e in str(self.node.try_get_context("support_notify_emails") or "").split(",")
            if e.strip()
        ]
        if support_notify_emails and not portal_enabled:
            raise ValueError("support_notify_emails needs portal_enabled=true.")
        for address in support_notify_emails:
            if "@" not in address or " " in address:
                raise ValueError(
                    f"support_notify_emails: '{address}' is not an email address."
                )
        reports_ai_summary = (
            str(self.node.try_get_context("reports_ai_summary") or "").lower() == "true"
        )
        if reports_ai_summary and not portal_enabled:
            raise ValueError("reports_ai_summary needs portal_enabled=true.")
        reports_schedule_day_raw = str(
            self.node.try_get_context("reports_schedule_day") or ""
        ).strip()
        reports_schedule_day = None
        if reports_schedule_day_raw:
            if not portal_enabled:
                raise ValueError("reports_schedule_day needs portal_enabled=true.")
            if not reports_schedule_day_raw.isdigit() or not (
                1 <= int(reports_schedule_day_raw) <= 28
            ):
                raise ValueError("reports_schedule_day must be a day of the month from 1 to 28.")
            reports_schedule_day = int(reports_schedule_day_raw)
        if api_desired_count < 0:
            raise ValueError("api_desired_count must be 0 or more.")
        extra_tags_raw = self.node.try_get_context("tags") or "{}"
        try:
            extra_tags = json.loads(extra_tags_raw) if isinstance(extra_tags_raw, str) else extra_tags_raw
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON in 'tags' context: {e}. Example: "
                "-c tags='{\"CostCenter\":\"4321\",\"Owner\":\"AMS-IT\"}'"
            ) from e
        if not isinstance(extra_tags, dict):
            raise ValueError("'tags' context must be a JSON object of key→value strings.")

        # ── Stack-wide tags (propagate to all taggable resources) ───────
        default_tags = {
            "Application": "ams-dashboard",
            "Environment": environment,
            "ManagedBy": "CDK",
        }
        for key, value in {**default_tags, **{k: str(v) for k, v in extra_tags.items()}}.items():
            cdk.Tags.of(self).add(key, value)

        # ── Networking ──────────────────────────────────────────────────
        # Prefer explicit subnet IDs when supplied; fall back to tag-based
        # discovery via Vpc.from_lookup (which only works if the VPC's
        # subnets are tagged with aws-cdk:subnet-type).
        private_subnet_ids_raw = self.node.try_get_context("private_subnet_ids") or ""
        azs_raw = self.node.try_get_context("availability_zones") or ""
        subnet_ids = [s.strip() for s in str(private_subnet_ids_raw).split(",") if s.strip()]
        azs = [a.strip() for a in str(azs_raw).split(",") if a.strip()]

        # vpc_cidr is needed if we'll be creating VPC interface endpoints
        # (they need to know the VPC's CIDR for their SG rules). Read it
        # up-front so it can also be passed to Vpc.from_vpc_attributes.
        vpc_cidr_context = self.node.try_get_context("vpc_cidr") or ""
        # private_route_table_ids is needed when creating the S3 gateway
        # endpoint — it adds a route via the gateway endpoint to whichever
        # route tables the subnets use. Must be the same length as
        # private_subnet_ids and in the same order.
        rtb_raw = self.node.try_get_context("private_route_table_ids") or ""
        rtbs = [r.strip() for r in str(rtb_raw).split(",") if r.strip()]

        if create_vpc:
            # Fresh-account path: provision a new VPC with 2 AZs.
            #
            # Default (nat_gateways=0): no NAT, ~$0/mo on the VPC itself.
            #   - Fargate tasks run in PUBLIC subnets with assign_public_ip=True
            #     so they can pull images from ECR and reach Atlassian / Cognito
            #     directly via the IGW. Inbound is still locked down by the
            #     task security group (only the ALB SG can reach them).
            #   - Aurora + internal ALB live in PRIVATE_WITH_EGRESS subnets
            #     (no NAT means no actual egress, but that's fine — neither
            #     needs to reach the internet).
            #
            # nat_gateways>=1: tasks move to PRIVATE_WITH_EGRESS subnets and
            #   reach the internet through NAT (~$33/mo per NAT). Pick this if
            #   policy prohibits public IPs on workloads, or if the SecOps team
            #   would rather pay for NAT than audit task SGs.
            nat_gateways_raw = self.node.try_get_context("nat_gateways")
            nat_gateways = int(nat_gateways_raw) if nat_gateways_raw is not None else 0
            vpc = ec2.Vpc(
                self,
                "Vpc",
                max_azs=2,
                nat_gateways=nat_gateways,
                subnet_configuration=[
                    ec2.SubnetConfiguration(
                        name="Public",
                        subnet_type=ec2.SubnetType.PUBLIC,
                        cidr_mask=24,
                    ),
                    ec2.SubnetConfiguration(
                        name="Private",
                        subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                        cidr_mask=24,
                    ),
                ],
            )
            # Aurora + internal ALB always sit in the private subnets.
            private_subnets = ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
            )
            # Fargate task placement depends on whether NAT exists.
            if nat_gateways > 0:
                task_subnets = private_subnets
                task_assign_public_ip = False
            else:
                task_subnets = ec2.SubnetSelection(
                    subnet_type=ec2.SubnetType.PUBLIC
                )
                task_assign_public_ip = True
        elif subnet_ids:
            if not azs:
                raise ValueError(
                    "When -c private_subnet_ids=... is set, also pass "
                    "-c availability_zones=us-west-2a,us-west-2b (one AZ per "
                    "subnet, same order)."
                )
            if len(subnet_ids) != len(azs):
                raise ValueError(
                    f"private_subnet_ids has {len(subnet_ids)} entries but "
                    f"availability_zones has {len(azs)}. Lengths must match."
                )
            if len(subnet_ids) < 2:
                raise ValueError(
                    "Provide at least 2 private subnet IDs in different AZs — "
                    "the internal ALB requires multi-AZ for HA."
                )
            vpc_attrs = dict(
                vpc_id=vpc_id,
                availability_zones=azs,
                private_subnet_ids=subnet_ids,
            )
            if vpc_cidr_context:
                vpc_attrs["vpc_cidr_block"] = vpc_cidr_context
            if rtbs:
                if len(rtbs) != len(subnet_ids):
                    raise ValueError(
                        f"private_route_table_ids has {len(rtbs)} entries but "
                        f"private_subnet_ids has {len(subnet_ids)}. Lengths must "
                        f"match (one route table ID per subnet, same order)."
                    )
                vpc_attrs["private_subnet_route_table_ids"] = rtbs
            vpc = ec2.Vpc.from_vpc_attributes(self, "Vpc", **vpc_attrs)
            private_subnets = ec2.SubnetSelection(subnets=vpc.private_subnets)
            task_subnets = private_subnets
            task_assign_public_ip = False
        else:
            vpc = ec2.Vpc.from_lookup(self, "Vpc", vpc_id=vpc_id)
            private_subnets = ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
            )
            task_subnets = private_subnets
            task_assign_public_ip = False

        # ── Secrets ─────────────────────────────────────────────────────
        django_secret = secretsmanager.Secret(
            self,
            "DjangoSecretKey",
            description="Django SECRET_KEY for AMS Dashboard.",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=64, exclude_punctuation=False, exclude_characters='"@/\\'
            ),
        )

        # JIRA creds — admin fills in via the AWS console after first deploy.
        jira_secret = secretsmanager.Secret(
            self,
            "JiraServiceAccount",
            description=(
                "JIRA SM credentials. Fill in JSON: "
                '{"JIRA_URL": "https://yourcompany.atlassian.net", '
                '"JIRA_EMAIL": "...", "JIRA_TOKEN": "..."}'
            ),
            secret_object_value={
                "JIRA_URL": cdk.SecretValue.unsafe_plain_text(""),
                "JIRA_EMAIL": cdk.SecretValue.unsafe_plain_text(""),
                "JIRA_TOKEN": cdk.SecretValue.unsafe_plain_text(""),
            },
        )

        # ── Aurora Postgres Serverless v2 ──────────────────────────────
        db_sg = ec2.SecurityGroup(
            self,
            "DbSg",
            vpc=vpc,
            description="Aurora Postgres for AMS Dashboard",
            allow_all_outbound=False,
        )
        db_cluster = rds.DatabaseCluster(
            self,
            "Db",
            # 16.11 is what the company cluster already runs after RDS
            # auto minor-version upgrades; 16.4 was withdrawn from new
            # cluster creation in 2026 (first personal-dev deploy failed on
            # it). Keep this at a version RDS still offers for *creation*.
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                version=rds.AuroraPostgresEngineVersion.VER_16_11
            ),
            writer=rds.ClusterInstance.serverless_v2("Writer"),
            # Auto-pause (min 0 ACU) is the single biggest cost lever for a
            # low-traffic environment: the 0.5 ACU floor alone is ~$44/mo.
            # Only enabled per environment via aurora_auto_pause_minutes.
            serverless_v2_min_capacity=0 if auto_pause_minutes else 0.5,
            serverless_v2_max_capacity=2.0,
            **(
                {"serverless_v2_auto_pause_duration": Duration.minutes(auto_pause_minutes)}
                if auto_pause_minutes
                else {}
            ),
            vpc=vpc,
            vpc_subnets=private_subnets,
            security_groups=[db_sg],
            default_database_name="ams_dashboard",
            credentials=rds.Credentials.from_generated_secret("ams"),
            removal_policy=RemovalPolicy.SNAPSHOT,
            backup=rds.BackupProps(retention=Duration.days(7)),
            # Belt-and-braces against accidental destruction. RemovalPolicy
            # already takes a final snapshot on CFN delete, but deletion
            # protection blocks the underlying `aws rds delete-db-cluster`
            # call entirely — including `--skip-final-snapshot`, which
            # would otherwise let an admin nuke the cluster with no record.
            deletion_protection=True,
        )

        # ── Cognito ────────────────────────────────────────────────────
        user_pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name=f"ams-dashboard{name_suffix}",
            sign_in_aliases=cognito.SignInAliases(email=True),
            self_sign_up_enabled=False,
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            removal_policy=RemovalPolicy.RETAIN,
        )
        app_client = user_pool.add_client(
            "AppClient",
            auth_flows=cognito.AuthFlow(
                user_password=True, admin_user_password=True
            ),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.EMAIL,
                    cognito.OAuthScope.PROFILE,
                ],
            ),
            generate_secret=False,
        )

        # In-app role gate.
        #   - admin  → full read/write. The AMS team lives here.
        #   - viewer → explicit read-only. Behavior matches "no group" today
        #              (the permission class only checks for 'admin'); the
        #              group exists so read-only stakeholders have a named,
        #              auditable role in the Cognito console instead of
        #              relying on "unassigned == read-only by default."
        # To promote a teammate, after deploy:
        #   aws cognito-idp admin-add-user-to-group \
        #       --user-pool-id <UserPoolId> \
        #       --username <email> --group-name admin
        cognito.CfnUserPoolGroup(
            self,
            "AdminGroup",
            user_pool_id=user_pool.user_pool_id,
            group_name="admin",
            description="Full read/write access to the AMS Dashboard.",
            precedence=1,
        )
        cognito.CfnUserPoolGroup(
            self,
            "ViewerGroup",
            user_pool_id=user_pool.user_pool_id,
            group_name="viewer",
            description=(
                "Read-only access. Intended for stakeholders who can browse "
                "the dashboard but not edit data."
            ),
            precedence=10,
        )

        # ── Cognito: customer portal pool (separate from staff) ────────
        # Customers and staff never share a pool: different signing keys and
        # issuers are what keep a customer token from ever authenticating
        # against a dashboard endpoint (see api/ams_dashboard/auth_cognito.py).
        portal_pool = None
        portal_client = None
        if portal_enabled:
            portal_url = f"https://{portal_host}" if portal_host else "the AMS Customer Portal"
            portal_pool = cognito.UserPool(
                self,
                "PortalUserPool",
                user_pool_name=f"ams-portal{name_suffix}",
                sign_in_aliases=cognito.SignInAliases(email=True),
                sign_in_case_sensitive=False,
                # Accounts exist only because staff invited them from the
                # dashboard (Customer Detail → Users → Invite to Portal).
                self_sign_up_enabled=False,
                # Authenticator-app MFA for every customer. TOTP needs no
                # SES/SNS setup, unlike email or SMS codes.
                mfa=cognito.Mfa.REQUIRED,
                mfa_second_factor=cognito.MfaSecondFactor(sms=False, otp=True),
                password_policy=cognito.PasswordPolicy(
                    min_length=12,
                    require_lowercase=True,
                    require_uppercase=True,
                    require_digits=True,
                    require_symbols=False,
                    temp_password_validity=Duration.days(7),
                ),
                account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
                user_invitation=cognito.UserInvitationConfig(
                    email_subject="Your AMS Customer Portal access",
                    email_body=(
                        "Hello,<br><br>"
                        "You have been given access to the AMS Customer Portal.<br><br>"
                        f"Sign in at {portal_url} with:<br>"
                        "Email: {username}<br>"
                        "Temporary password: {####}<br><br>"
                        "You will be asked to choose a new password and to set up an "
                        "authenticator app (such as Microsoft Authenticator or Google "
                        "Authenticator). The temporary password expires in 7 days."
                    ),
                ),
                # Customer identities are real data in prod; in other
                # environments they are throwaway, and a retained pool only
                # leaves orphans behind after a failed deploy.
                removal_policy=(
                    RemovalPolicy.RETAIN if environment == "prod" else RemovalPolicy.DESTROY
                ),
            )
            portal_client = portal_pool.add_client(
                "PortalAppClient",
                auth_flows=cognito.AuthFlow(user_password=True),
                generate_secret=False,
                prevent_user_existence_errors=True,
                enable_token_revocation=True,
                id_token_validity=Duration.minutes(60),
                access_token_validity=Duration.minutes(60),
                # Short on purpose: a customer re-authenticates (password +
                # MFA) at least daily. The staff client keeps the 30-day default.
                refresh_token_validity=Duration.days(1),
            )

        # ── Container image (CDK builds + pushes to ECR) ───────────────
        image_asset = ecr_assets.DockerImageAsset(
            self,
            "ApiImage",
            directory=str(REPO_ROOT),
            file="Dockerfile",
            platform=ecr_assets.Platform.LINUX_AMD64,
        )
        image = ecs.ContainerImage.from_docker_image_asset(image_asset)

        # ── ECS cluster ────────────────────────────────────────────────
        cluster = ecs.Cluster(
            self,
            "Cluster",
            vpc=vpc,
            container_insights_v2=(
                ecs.ContainerInsights.ENABLED
                if container_insights
                else ecs.ContainerInsights.DISABLED
            ),
        )

        log_group = logs.LogGroup(
            self,
            "ApiLogs",
            log_group_name=f"/ams-dashboard{name_suffix}/api",
            retention=logs.RetentionDays.TWO_WEEKS,
            # RETAIN so logs survive stack rollback — without this, a CFN
            # rollback after a failed first deploy nukes the log group along
            # with the rest of the stack, and we lose the container's stdout
            # that explains why it failed.
            removal_policy=RemovalPolicy.RETAIN,
        )

        # ── Reports bucket (approved customer report PDFs) ─────────────
        reports_bucket = None
        if portal_enabled:
            reports_bucket = s3.Bucket(
                self,
                "ReportsBucket",
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                encryption=s3.BucketEncryption.S3_MANAGED,
                enforce_ssl=True,
                versioned=True,
                object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
                # Delivered reports are records: keep them in prod. Elsewhere
                # the bucket goes with the stack (empty it first).
                removal_policy=(
                    RemovalPolicy.RETAIN if environment == "prod" else RemovalPolicy.DESTROY
                ),
            )

        # Env + secrets are shared by API and sync tasks.
        common_env = {
            "DEBUG": "False",
            "AUTH_BYPASS": "0",
            "ALLOWED_HOSTS": "*",  # internal ALB only
            "DB_NAME": "ams_dashboard",
            "COGNITO_REGION": self.region,
            "COGNITO_USER_POOL_ID": user_pool.user_pool_id,
            "COGNITO_APP_CLIENT_ID": app_client.user_pool_client_id,
        }
        if portal_pool is not None:
            common_env.update(
                {
                    "PORTAL_COGNITO_USER_POOL_ID": portal_pool.user_pool_id,
                    "PORTAL_COGNITO_APP_CLIENT_ID": portal_client.user_pool_client_id,
                    "PORTAL_HOST": portal_host,
                    "PORTAL_STAFF_EMAIL_DOMAINS": portal_staff_domains,
                    "REPORTS_BUCKET": reports_bucket.bucket_name,
                    "PORTAL_EMAIL_MODE": "ses" if portal_email_from else "log",
                    "PORTAL_EMAIL_FROM": portal_email_from,
                    "PORTAL_EMAIL_ALLOW": ",".join(portal_email_allow),
                    "SUPPORT_NOTIFY_EMAILS": ",".join(support_notify_emails),
                    # Only used for the link in ticket emails to staff.
                    "DASHBOARD_HOST": domain_name,
                }
            )
        if domain_name:
            # Django admin and any other session/CSRF-protected view must
            # trust the public origin once the app is reached via a real
            # hostname over HTTPS. The wildcard covers sibling hostnames
            # (e.g. the customer portal) that share this backend.
            common_env["CSRF_TRUSTED_ORIGINS"] = (
                f"https://{domain_name},https://*.{domain_name}"
            )
        # Anthropic API key for AI-drafted ticket summaries. Created with a
        # placeholder; an admin puts the real key in afterwards, so the key
        # is never in the template, the repo or a deploy log. Only the API
        # service and the monthly draft task receive it.
        ai_secrets = {}
        anthropic_secret = None
        if reports_ai_summary:
            anthropic_secret = secretsmanager.Secret(
                self,
                "AnthropicApiKey",
                description=(
                    "Anthropic API key for AI-drafted ticket summaries in monthly "
                    'reports. Replace the placeholder "unset" with the key, then '
                    "restart the API service."
                ),
                secret_string_value=cdk.SecretValue.unsafe_plain_text("unset"),
            )
            ai_secrets = {"ANTHROPIC_API_KEY": ecs.Secret.from_secrets_manager(anthropic_secret)}

        common_secrets = {
            "SECRET_KEY": ecs.Secret.from_secrets_manager(django_secret),
            "DB_HOST": ecs.Secret.from_secrets_manager(db_cluster.secret, "host"),
            "DB_PORT": ecs.Secret.from_secrets_manager(db_cluster.secret, "port"),
            "DB_USER": ecs.Secret.from_secrets_manager(db_cluster.secret, "username"),
            "DB_PASSWORD": ecs.Secret.from_secrets_manager(db_cluster.secret, "password"),
            "JIRA_URL": ecs.Secret.from_secrets_manager(jira_secret, "JIRA_URL"),
            "JIRA_EMAIL": ecs.Secret.from_secrets_manager(jira_secret, "JIRA_EMAIL"),
            "JIRA_TOKEN": ecs.Secret.from_secrets_manager(jira_secret, "JIRA_TOKEN"),
        }

        # ── API service (internal ALB → Fargate) ───────────────────────
        hosted_zone = (
            route53.HostedZone.from_hosted_zone_attributes(
                self,
                "HostedZone",
                hosted_zone_id=hosted_zone_id,
                zone_name=hosted_zone_name,
            )
            if domain_name
            else None
        )
        if cert_arn:
            certificate = acm.Certificate.from_certificate_arn(self, "ApiCert", cert_arn)
        elif domain_name:
            # DNS-validated cert in the ALB's region. The wildcard SAN lets
            # later hostnames under the same domain (the customer portal at
            # portal.<domain_name>, for one) reuse this single certificate.
            certificate = acm.Certificate(
                self,
                "ApiCert",
                domain_name=domain_name,
                subject_alternative_names=[f"*.{domain_name}"],
                validation=acm.CertificateValidation.from_dns(hosted_zone),
            )
        else:
            certificate = None

        api_service = ecs_patterns.ApplicationLoadBalancedFargateService(
            self,
            "ApiService",
            cluster=cluster,
            cpu=256,
            memory_limit_mib=512,
            # The pattern construct refuses 0; parked environments get 0
            # via a property override just below.
            desired_count=max(api_desired_count, 1),
            public_load_balancer=public_alb,
            task_subnets=task_subnets,
            assign_public_ip=task_assign_public_ip,
            certificate=certificate,
            # With a zone, the construct creates the A/alias record for
            # domain_name → this ALB.
            domain_name=domain_name or None,
            domain_zone=hosted_zone,
            redirect_http=bool(certificate),
            protocol=elbv2.ApplicationProtocol.HTTPS if certificate else elbv2.ApplicationProtocol.HTTP,
            task_image_options=ecs_patterns.ApplicationLoadBalancedTaskImageOptions(
                image=image,
                container_port=8000,
                environment=common_env,
                secrets={**common_secrets, **ai_secrets},
                log_driver=ecs.LogDriver.aws_logs(
                    stream_prefix="api", log_group=log_group
                ),
            ),
            health_check_grace_period=Duration.seconds(60),
            # Circuit breaker still fires when tasks repeatedly fail to
            # start, but we set rollback=False so the failing tasks (and
            # their stop reasons) stay visible for debugging instead of
            # being torn down. Re-enable rollback once the first deploy is
            # known-good.
            circuit_breaker=ecs.DeploymentCircuitBreaker(enable=True, rollback=False),
            min_healthy_percent=50,
            max_healthy_percent=200,
        )
        api_service.target_group.configure_health_check(
            path="/health", healthy_http_codes="200"
        )
        if api_desired_count == 0:
            api_service.service.node.default_child.add_property_override("DesiredCount", 0)

        if portal_pool is not None:
            # Exactly the admin calls api/portal/cognito.py makes, on exactly
            # this pool. Sign-in itself uses the public client API (no IAM).
            portal_pool.grant(
                api_service.task_definition.task_role,
                "cognito-idp:AdminCreateUser",
                "cognito-idp:AdminGetUser",
                "cognito-idp:AdminDisableUser",
                "cognito-idp:AdminEnableUser",
                "cognito-idp:AdminUserGlobalSignOut",
            )
            # Reports: the API writes a PDF once (on approval) and reads it
            # back for downloads. No delete, no list.
            reports_bucket.grant_put(api_service.task_definition.task_role)
            reports_bucket.grant_read(api_service.task_definition.task_role)
            if portal_email_from:
                send_conditions = {"StringEquals": {"ses:FromAddress": portal_email_from}}
                if portal_email_allow:
                    # Second lock behind the app's own check: SES refuses
                    # any message with a recipient outside the list.
                    send_conditions["ForAllValues:StringEqualsIgnoreCase"] = {
                        "ses:Recipients": portal_email_allow
                    }
                api_service.task_definition.task_role.add_to_principal_policy(
                    iam.PolicyStatement(
                        actions=["ses:SendEmail"],
                        resources=["*"],
                        conditions=send_conditions,
                    )
                )
            if portal_host and hosted_zone is not None:
                # Same ALB, same wildcard certificate; Django splits the two
                # hostnames (api/ams_dashboard/middleware.py).
                route53.ARecord(
                    self,
                    "PortalAliasRecord",
                    zone=hosted_zone,
                    record_name=portal_host,
                    target=route53.RecordTarget.from_alias(
                        route53_targets.LoadBalancerTarget(api_service.load_balancer)
                    ),
                )
        db_cluster.connections.allow_default_port_from(api_service.service)

        # ── VPC endpoints (optional, when the VPC has no NAT/IGW egress) ──
        add_endpoints = str(self.node.try_get_context("add_vpc_endpoints") or "").lower() == "true"
        if add_endpoints:
            if not vpc_cidr_context:
                raise ValueError(
                    "When -c add_vpc_endpoints=true is set, also pass "
                    "-c vpc_cidr=<VPC CIDR, e.g. 172.31.0.0/16>. The "
                    "endpoint security group needs to allow HTTPS from "
                    "anywhere in the VPC."
                )
            if not rtbs:
                raise ValueError(
                    "When -c add_vpc_endpoints=true is set, also pass "
                    "-c private_route_table_ids=<rtb-id>[,<rtb-id>] (one "
                    "per subnet, same order as private_subnet_ids). The S3 "
                    "gateway endpoint needs to add its route to those route "
                    "tables. If all subnets use the VPC's main route table, "
                    "repeat the same RTB ID."
                )
            vpc_cidr = vpc_cidr_context
            endpoint_sg = ec2.SecurityGroup(
                self,
                "VpcEndpointSg",
                vpc=vpc,
                description="HTTPS inbound to AWS service interface endpoints",
                allow_all_outbound=False,
            )
            endpoint_sg.add_ingress_rule(
                ec2.Peer.ipv4(vpc_cidr),
                ec2.Port.tcp(443),
                "HTTPS from anywhere in this VPC",
            )

            interface_services = [
                ("SecretsManager", ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER),
                ("EcrApi", ec2.InterfaceVpcEndpointAwsService.ECR),
                ("EcrDkr", ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER),
                ("Logs", ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS),
            ]
            for name, svc in interface_services:
                ec2.InterfaceVpcEndpoint(
                    self,
                    f"VpcEndpoint{name}",
                    vpc=vpc,
                    service=svc,
                    subnets=private_subnets,
                    security_groups=[endpoint_sg],
                    private_dns_enabled=True,
                )
            # ECR layer storage lives in S3 — gateway endpoint is free and
            # required for image pulls when there's no NAT/IGW.
            ec2.GatewayVpcEndpoint(
                self,
                "VpcEndpointS3",
                vpc=vpc,
                service=ec2.GatewayVpcEndpointAwsService.S3,
                subnets=[private_subnets],
            )

        # ── Migration task definition (manual: aws ecs run-task) ───────
        migration_task = ecs.FargateTaskDefinition(
            self, "MigrationTask", cpu=256, memory_limit_mib=512
        )
        django_secret.grant_read(migration_task.task_role)
        jira_secret.grant_read(migration_task.task_role)
        db_cluster.secret.grant_read(migration_task.task_role)
        migration_task.add_container(
            "migrate",
            image=image,
            command=["python", "manage.py", "migrate", "--noinput"],
            environment=common_env,
            secrets=common_secrets,
            logging=ecs.LogDriver.aws_logs(
                stream_prefix="migrate", log_group=log_group
            ),
        )
        # When the admin runs the migration task they should attach the API
        # service's security group; the DB already permits that SG.

        # ── Scheduled JIRA sync workers ────────────────────────────────
        sync_log_group = logs.LogGroup(
            self,
            "SyncLogs",
            log_group_name=f"/ams-dashboard{name_suffix}/jira-sync",
            retention=logs.RetentionDays.TWO_WEEKS,
            removal_policy=RemovalPolicy.RETAIN,
        )

        def _scheduled_sync(
            name: str,
            mgmt_command: str,
            schedule: appscaling.Schedule,
            task_log_group: logs.ILogGroup = sync_log_group,
            extra_secrets: dict | None = None,
        ):
            task_def = ecs.FargateTaskDefinition(
                self, f"{name}Task", cpu=256, memory_limit_mib=512
            )
            django_secret.grant_read(task_def.task_role)
            jira_secret.grant_read(task_def.task_role)
            db_cluster.secret.grant_read(task_def.task_role)
            task_def.add_container(
                name,
                image=image,
                command=["python", "manage.py", *mgmt_command.split()],
                environment=common_env,
                secrets={**common_secrets, **(extra_secrets or {})},
                logging=ecs.LogDriver.aws_logs(
                    stream_prefix=name, log_group=task_log_group
                ),
            )
            scheduled = ecs_patterns.ScheduledFargateTask(
                self,
                name,
                cluster=cluster,
                scheduled_fargate_task_definition_options=ecs_patterns.ScheduledFargateTaskDefinitionOptions(
                    task_definition=task_def
                ),
                schedule=schedule,
                subnet_selection=task_subnets,
            )
            # ScheduledFargateTask doesn't expose assign_public_ip directly
            # (open CDK gap). When tasks run in public subnets we need to
            # set it via CfnRule property override so they can reach Atlassian
            # + ECR — SG still blocks all inbound from the SG defaulted by
            # the construct.
            if task_assign_public_ip:
                cfn_rule = scheduled.event_rule.node.default_child
                cfn_rule.add_property_override(
                    "Targets.0.EcsParameters.NetworkConfiguration.AwsVpcConfiguration.AssignPublicIp",
                    "ENABLED",
                )
            # Allow the scheduled task's SG to reach the DB.
            for sg in scheduled.task.security_groups:
                db_cluster.connections.allow_default_port_from(sg)
            return task_def

        jira_sync_enabled = (
            str(self.node.try_get_context("jira_sync_enabled") or "true").lower() != "false"
        )
        if jira_sync_enabled:
            _scheduled_sync(
                "JiraSyncOrgs",
                "sync_jira_orgs",
                appscaling.Schedule.rate(Duration.hours(6)),
            )
            _scheduled_sync(
                "JiraSyncUsers",
                "sync_jira_users",
                appscaling.Schedule.rate(Duration.hours(6)),
            )
            _scheduled_sync(
                "JiraSyncTickets",
                "sync_jira_tickets",
                appscaling.Schedule.rate(Duration.minutes(30)),
            )
        # else: synthetic-data environment — no schedules, so nothing in this
        # account ever calls the real JIRA tenant. The sync commands still
        # exist in the image and can be run by hand if ever needed.

        # ── Monthly draft reports ──────────────────────────────────────
        # Early in the month, create last month's draft report for every
        # contracted customer. The command only fills gaps, so a manual
        # run and the schedule never collide; approving and emailing stay
        # with staff. Needs no bucket access: PDFs are only stored on
        # approval, by the API.
        # Where JIRA is in use the task first fetches the month's tickets for
        # the Support Tickets section; a synthetic environment (JIRA sync
        # off) never calls JIRA and takes its tickets from the seed.
        if reports_schedule_day is not None:
            _scheduled_sync(
                "ReportsGenerateDrafts",
                "generate_reports --sync-tickets" if jira_sync_enabled else "generate_reports",
                appscaling.Schedule.cron(
                    minute="0", hour="9", day=str(reports_schedule_day), month="*"
                ),
                task_log_group=log_group,
                extra_secrets=ai_secrets,
            )

        # ── Outputs ────────────────────────────────────────────────────
        cdk.CfnOutput(self, "AlbDnsName", value=api_service.load_balancer.load_balancer_dns_name)
        cdk.CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        cdk.CfnOutput(self, "ApiServiceName", value=api_service.service.service_name)
        cdk.CfnOutput(self, "MigrationTaskArn", value=migration_task.task_definition_arn)
        cdk.CfnOutput(self, "UserPoolId", value=user_pool.user_pool_id)
        cdk.CfnOutput(self, "AppClientId", value=app_client.user_pool_client_id)
        cdk.CfnOutput(self, "DbClusterEndpoint", value=db_cluster.cluster_endpoint.hostname)
        cdk.CfnOutput(self, "DjangoSecretArn", value=django_secret.secret_arn)
        cdk.CfnOutput(self, "JiraSecretArn", value=jira_secret.secret_arn)
        if domain_name:
            cdk.CfnOutput(self, "AppUrl", value=f"https://{domain_name}")
        if portal_pool is not None:
            cdk.CfnOutput(self, "PortalUserPoolId", value=portal_pool.user_pool_id)
            cdk.CfnOutput(self, "PortalAppClientId", value=portal_client.user_pool_client_id)
            cdk.CfnOutput(self, "ReportsBucketName", value=reports_bucket.bucket_name)
            if anthropic_secret is not None:
                cdk.CfnOutput(self, "AnthropicSecretArn", value=anthropic_secret.secret_arn)
            if portal_host:
                cdk.CfnOutput(self, "PortalUrl", value=f"https://{portal_host}")
