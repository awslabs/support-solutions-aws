# Services: what Multi-Account Quota Agent can watch and how it finds usage

## The catalog

`source/lambda/services/quotaIntelligenceAgent/src/catalog/services.json` lists the AWS services Multi-Account Quota Agent
knows how to present: 64 service codes in 11 categories, each with a display name, a short note and a
`default` flag. The UI's service picker reads it through `GET /catalog`; the pipeline and the fleet scan use
the defaults when you name no services.

| Category | Service codes (default scan set marked *) |
|---|---|
| compute | ec2*, lambda*, batch, autoscaling, elasticbeanstalk |
| containers | ecs*, eks*, ecr, fargate |
| database | dynamodb*, rds*, elasticache*, dax |
| storage | ebs*, elasticfilesystem, glacier, backup, fsx, transfer |
| networking | vpc*, elasticloadbalancing*, route53*, route53resolver, cloudfront, directconnect, AWSCloudMap |
| integration | apigateway*, sqs*, sns*, states*, events, appsync, mq |
| analytics | kinesis*, es*, firehose, kafka, glue, athena, redshift, elasticmapreduce |
| machine-learning | sagemaker*, bedrock*, textract, comprehend, rekognition |
| management | cloudformation*, logs*, monitoring, ssm, config, cloudtrail, servicecatalog, organizations, xray |
| security | kms*, secretsmanager*, acm, iam, wafv2, cognito-idp, guardduty |
| developer-tools | codebuild, codepipeline |

The default scan set is 23 services, chosen because their quotas are the ones that most often stop a launch or
throttle a workload. A unit test checks every code in the file against a checked-in list of Service Quotas
service codes, so a typo cannot ship.

**Change what is scanned.**

- For one question or run, name the services in the request: the Pipeline page's Services field, or "check
  my DynamoDB and SQS quotas" in chat.
- For the scheduled fleet scan and for runs that name no services, edit the `default` flags in `services.json`
  and redeploy; the stack sets `SCAN_SERVICES` from them. Regions come from the account's registration, or from
  `SCAN_REGIONS` (comma list) and the deployment Region when none is set.
- For a dashboard of its own, create a workload: a saved scope of services, accounts and Regions. The scheduled scan
  runs the union of the scopes of all workloads once and slices the result per workload, so you can watch a service that is
  not in the catalog by typing its code ([WORKLOADS.md](WORKLOADS.md)).
- To add a service, add an entry with `code`, `name`, `category`, `default` and `notes`. The code must be a
  Service Quotas service code: `aws service-quotas list-services --query 'Services[].ServiceCode'`.

## How usage is found

Utilization is usage divided by the quota's current value. Usage comes from the first source that has it:

1. **The quota's own usage metric.** Many quotas publish one: Service Quotas returns the CloudWatch metric
   (usually in the `AWS/Usage` namespace) with the quota. Multi-Account Quota Agent reads these in batches with
   `GetMetricData` over the last six hours at hourly resolution for questions and pipeline runs (the scheduled fleet scan reads
   three hours at five-minute resolution), up to 500 series per call, and takes the latest value. This is the path for the quotas
   that publish a usage metric.
2. **A usage-provider plug-in** for quotas with no usage metric. The built-in `bedrock_usage` covers the
   Bedrock rate quotas (below). You can add your own, see [PLUGINS.md](PLUGINS.md).
3. **Trusted Advisor**, as a tool the chat agent can call (`trusted_advisor_service_limits`), when your support
   plan allows the AWS Support API. It is a cross-check, not a source for the scheduled scan.

A quota with none of these is still listed with its value, but it has no utilization, so it cannot trigger a
finding and cannot be forecast. Many quotas are of this kind. The tools say "no usage data" rather than guess.

Severity rules are shared by the pipeline and the fleet scan: **WATCH** below 80 percent (shown when you
lower the threshold), **WARN** from 80 percent, **ERROR** from 90 percent. Forecasts need enough history
to be meaningful; the answer states its confidence, and low confidence should not be quoted as a date.

## Speed: how 23 services fit in an API call

An interactive API call must finish in 29 seconds. The chat scan tools list quotas for services in parallel,
batch metric reads (hundreds of series per call rather than one call per quota), cache results briefly, and have
a 12-second budget (`SCAN_BUDGET_SECONDS`): a request that cannot finish in time returns what it has with a message that the result is
partial, and names what was left out; it does not fail silently.

`POST /pipeline` runs inline with a 24-second working budget. Targets (account and Region pairs) are scanned in
parallel, but the services inside one target are read one after another, so a run over many services can reach
the budget. When it does, the run stops starting new work and returns status `timeout` with the quotas found so
far, and the detect step records a `TimeBudget` entry for the services it did not read; it never lets API Gateway cut the call off silently. Anything broader than one
account, one Region and the default services belongs to the scheduled fleet scan
([MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)), which runs every 3 hours by default (`FleetScanSchedule`) and keeps the cached quota lists warm (they stay fresh for 4 hours) without a time limit set by API Gateway.

## Bedrock quotas

Bedrock publishes no usage metric for its tokens-per-minute and requests-per-minute quotas, which are set per
model. The `bedrock_usage` plug-in fills the gap:

- It parses the quota name ("... tokens per minute for `<model>`"), finds the model's `ModelId` series in the
  `AWS/Bedrock` namespace, and reports the **busiest single minute of the last hour**, because these quotas
  throttle on the peak minute and not on the average.
- Tokens are input plus output tokens (`InputTokenCount`, `OutputTokenCount`); requests are `Invocations`.
  Where Bedrock applies an output-token burndown multiplier to a model, the quota is consumed faster than this
  figure shows, so treat the number as a lower bound for those models.
- Cross-Region inference profiles (for example `us.` and `global.` ids) have their own series. The plug-in
  matches profiles whose scope fits the quota (Regional or global); a quota whose model cannot be matched
  reports no usage.
- It needs `cloudwatch:GetMetricData` and `cloudwatch:ListMetrics`, in the hub or, for another account, in the
  spoke role.
- Because the metric is the last hour's peak, an account that has not called the model recently reports 0.
  Ask a question first if you want a non-zero demonstration.

Bedrock is in the default scan set so that the rate quotas of the model that the agent itself uses are watched. The match is by
the words of the quota name, not by an id, so it holds for some model families only: a quota whose name does not contain
the tokens of the model id reports no usage, and application inference profiles are not matched. Check the
quota of your model on a dashboard before you rely on it.

## Services that publish no usage data

Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands below before you rely on Multi-Account Quota Agent for it.

What one account showed on 2026-10-13 (read-only calls, one account and one Region; your account may differ):

| Service code | Quotas listed | Quotas with a usage metric |
|---|---|---|
| `medialive` | 24 | 0 |
| `mediaconnect` | 9 | 0 |
| `mediapackage` | 22 | 0 |
| `mediastore` | 7 | 0 |
| `mediatailor` | 0 | 0 |
| `mediaconvert` | 74 | 30 |

For `mediatailor` the call `list-service-quotas`, which is the call Multi-Account Quota Agent makes, returned no quota. That call returns applied quota values only, so this does not show that the service has no quotas; the agent cannot show a quota that this call does not return. For `medialive`, `mediaconnect`, `mediapackage` and `mediastore` Multi-Account Quota Agent lists the quotas it can see but cannot tell how close they are to their limits. `mediaconvert` is partly covered: 30 of its 74 quotas have a usage metric, so the agent can show a percentage for them when the metric has data (no `mediaconvert` scan was run in that account); the other 44 have none. The same account listed no CloudWatch metric in the namespaces `AWS/MediaLive`, `AWS/MediaConnect`, `AWS/MediaConvert` and `AWS/MediaPackage`. That shows only that CloudWatch listed no such metrics for this account; it does not show whether these services publish metrics when resources exist. `aws service-quotas list-services` returned eight Elemental service codes in that account: `elemental-inference`, `mediaconnect`, `mediaconvert`, `medialive`, `mediapackage`, `mediapackagev2`, `mediastore` and `mediatailor`. The quotas of `elemental-inference` and `mediapackagev2` were not counted in that run, and the loop below was checked on sample JSON only.

Check a service yourself before you add it to a workload or rely on its dashboard. Multi-Account Quota Agent needs two things for a quota: that Service Quotas lists it, and that the quota has a usage metric (or that a usage-provider plug-in covers it). The commands below count both, in the account and Region you run them in. The loop needs `jq`:

```bash
# Does Service Quotas list the service at all?
aws service-quotas list-services --query "Services[?contains(ServiceName,'Elemental')]"

# For each service code: how many quotas, and how many of them publish a usage metric?
for c in elemental-inference medialive mediaconnect mediapackage mediapackagev2 mediaconvert mediastore mediatailor; do
  echo "$c"
  aws service-quotas list-service-quotas --service-code $c --max-items 1000 --output json \
    | jq '[(.Quotas // [] | length), ([(.Quotas // [])[] | select(.UsageMetric != null)] | length)]'
done

# Does the service publish metrics to CloudWatch?
aws cloudwatch list-metrics --namespace AWS/MediaLive --max-items 20
```

The `jq` filter prints two numbers: the quotas the service has, and how many of them carry a `UsageMetric`. The command filters the merged output with `jq` because the AWS CLI applies `--query` page by page ([pagination](https://docs.aws.amazon.com/cli/latest/userguide/cli-usage-pagination.html)). If the first number is 0, `list-service-quotas` returns no quota for the service and Multi-Account Quota Agent has nothing to show. If the first number is above 0 and the second is 0 and no usage-provider plug-in covers the service, the agent lists the quotas it can see but cannot tell how close they are to their limits: the workload dashboard says "No usage data". The service codes above are examples; list yours with `aws service-quotas list-services --query 'Services[].ServiceCode'`.

What Multi-Account Quota Agent reports for such a service is "no usage data", never a made-up percentage and never a green status. A workload whose quotas all lack usage data shows No data instead of Healthy ([WORKLOADS.md](WORKLOADS.md)).
