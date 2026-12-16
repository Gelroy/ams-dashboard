# Deploy environments

One file per deployable environment. `infra/scripts/deploy.sh --env <name>`
and `infra/scripts/run-task.sh --env <name> …` source `<name>.env` and
**refuse to run unless the active AWS profile resolves to `AWS_ACCOUNT_ID`**.
That guard is what keeps a personal-account experiment from ever landing in
the company account (or vice versa).

| Variable | Meaning |
|---|---|
| `AWS_PROFILE` | Named profile in `~/.aws/config` to deploy with |
| `AWS_REGION` | Target region (must be CDK-bootstrapped with qualifier `amsdash01`) |
| `AWS_ACCOUNT_ID` | The account the profile *must* resolve to |
| `STACK` | CloudFormation stack name (`-c stack_name`) |
| `ENVIRONMENT` | `-c environment` — tag value and resource-name suffix (prod = no suffix) |
| `PUBLIC_ALB` | `true` for an internet-facing ALB |
| `ALLOW_PUBLIC_HTTP` | `true` only while there is no certificate at all |
| `ACM_CERT_ARN` | Pre-issued certificate (optional; overrides issuing one) |
| `DOMAIN_NAME` / `HOSTED_ZONE_ID` / `HOSTED_ZONE_NAME` | Issue a cert + create the DNS alias (see stack docstring) |
| `JIRA_SYNC_ENABLED` | `false` disables the scheduled JIRA sync tasks |
| `AURORA_AUTO_PAUSE_MINUTES` | `0` keeps the 0.5 ACU floor; 5–1440 lets Aurora pause to 0 ACU after that many idle minutes |
| `API_DESIRED_COUNT` | API tasks to run; `0` parks the environment |
| `PORTAL_ENABLED` | `true` creates the customer Cognito pool and `portal.<DOMAIN_NAME>` |
| `PORTAL_STAFF_EMAIL_DOMAINS` | Comma-separated domains never invited as customers (default `imt.ca`) |
| `PORTAL_EMAIL_FROM` | Sender for customer emails ("your report is ready"). Must be a verified SES identity. Unset = nothing is sent; recipients are only recorded |
| `PORTAL_EMAIL_ALLOW` | Comma-separated addresses that are the only ones email may be sent to. For environments with made-up users: everyone else is recorded as not sent, and the API's permission to send is limited to the same list. Unset = no restriction. Needs `PORTAL_EMAIL_FROM` |
| `SUPPORT_NOTIFY_EMAILS` | Comma-separated staff mailbox(es) told about new tickets and customer replies. Unset = staff are not emailed about tickets. Sent from `PORTAL_EMAIL_FROM`; while that is unset nothing is sent, only recorded |
| `REPORTS_SCHEDULE_DAY` | Day of the month (1-28) on which last month's draft reports are created automatically, 09:00 UTC. Unset = no schedule; generate from the Reports screen |
| `REPORTS_AI_SUMMARY` | `true` adds a secret for an Anthropic API key and lets reports ask Claude to draft the ticket summary. Off until the key is put into the secret. Sends ticket figures and titles to api.anthropic.com |

Files are plain `KEY=value` lines (sourced by bash) — no quotes needed, no
secrets allowed.

## Values that must not be committed

`deploy.sh` and `run-task.sh` also read `<name>.local.env` next to the
environment file when it exists. Git ignores it. Use it for values that
do not belong in a public repository, such as a personal address in
`PORTAL_EMAIL_ALLOW` or `SUPPORT_NOTIFY_EMAILS`. It is read second, so it
can add to or override the committed file.
