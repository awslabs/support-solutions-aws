# Well-Architected Framework Pillar Mapping

How this Guidance aligns to the six pillars of the
[AWS Well-Architected Framework](https://aws.amazon.com/architecture/well-architected/). Each pillar
answers what services are used, how they help, and why it matters, followed by the combined
paragraph for the Guidance page.

## Operational Excellence

- **What:** Amazon CloudWatch, Amazon Simple Queue Service (Amazon SQS), AWS CloudFormation
- **How:** The collector publishes image counts per status and the number of accounts and Regions
  it could not scan to CloudWatch, and writes a log line per target. A run that fails as a whole
  goes to an Amazon SQS dead-letter queue watched by a CloudWatch alarm. The hub stack and the
  spoke roles are deployed as code with CloudFormation and CloudFormation StackSets.
- **Why:** You see both the patch status of your SageMaker AI containers and the health of the
  scanner in one place, and you can roll out changes the same way across every account.

**Guidance page:** Amazon CloudWatch shows how many of your Amazon SageMaker AI containers are past
or near end of patch, and which accounts or Regions the last scan could not reach. A run that fails
completely lands in an Amazon SQS dead-letter queue with a CloudWatch alarm on it, so a broken scan
does not go unnoticed. Because the hub stack and spoke roles are deployed with AWS CloudFormation
and StackSets, you change and redeploy the Guidance consistently across accounts.

## Security

- **What:** AWS Identity and Access Management (IAM), AWS Security Token Service (AWS STS), AWS Key
  Management Service (AWS KMS), Amazon Simple Storage Service (Amazon S3)
- **How:** The collector role and the spoke roles allow only `List` and `Describe` actions on
  SageMaker AI. Writes are scoped to one metric namespace, one topic, one table, and one bucket.
  Cross-account access requires an external ID and a spoke role Amazon Resource Name (ARN) that matches an allowed
  pattern. The Amazon Simple Notification Service (Amazon SNS) topic and the S3 bucket are encrypted with AWS KMS, the Amazon DynamoDB
  status table is encrypted at rest, the bucket blocks
  public access and refuses requests without Transport Layer Security (TLS), and the Guidance has no inbound endpoint.
- **Why:** The scanner can read container details across many accounts without being able to change
  any workload, and the inventory it produces stays private.

**Guidance page:** IAM policies grant the collector and the cross-account spoke roles read-only
access to Amazon SageMaker AI, and scope every write to a single CloudWatch namespace, Amazon SNS
topic, Amazon DynamoDB table, and Amazon S3 bucket. AWS STS requires an external ID for every
cross-account role, which protects against the confused deputy problem. AWS KMS encrypts the alert
topic and the inventory bucket, which blocks public access and accepts only TLS requests.

## Reliability

- **What:** AWS Lambda, Amazon SQS, Amazon DynamoDB
- **How:** The collector reads every page of each list call, retries throttled calls with
  exponential backoff and jitter, and records a failed account or Region without stopping the run.
  It takes the run time from the schedule, so a repeated invocation writes the same datapoints.
  DynamoDB keeps each container's last status, so a container alerts once when its status changes.
- **Why:** One unreachable account does not hide the rest of your fleet, and your team gets one alert
  per change instead of the same alert every day.

**Guidance page:** The AWS Lambda collector retries throttled Amazon SageMaker AI calls with
exponential backoff and jitter, and records an account or Region it cannot reach without stopping
the rest of the scan. Amazon DynamoDB stores each container's last status so that alerts are sent
once per change, and an Amazon SQS dead-letter queue keeps any run that fails completely for
investigation.

## Performance Efficiency

- **What:** AWS Lambda, Amazon DynamoDB
- **How:** Classification is a local lookup against release metadata bundled with the function, with
  no network calls. Status reads and writes use DynamoDB batch operations. The adaptive retry mode
  adds client-side rate limiting when you scan many accounts.
- **Why:** Scan time depends on the number of SageMaker AI API calls rather than on processing, and
  the scanner backs off instead of competing with your own tooling for API capacity.

**Guidance page:** The AWS Lambda collector classifies each container against release metadata
bundled with the function, so classification adds no network calls. Amazon DynamoDB batch
operations read and write container status in groups, and an optional adaptive retry mode limits the
request rate on large multi-account scans so the scanner does not compete with your own tools for
Amazon SageMaker AI API capacity.

## Cost Optimization

- **What:** AWS Lambda, Amazon CloudWatch embedded metric format, Amazon DynamoDB on-demand capacity
- **How:** The collector runs on a schedule rather than continuously and is billed only for run time.
  The default `emf` metric strategy creates six custom metrics whatever the fleet size; per-image
  metrics are an explicit opt-in. DynamoDB uses on-demand capacity, so you pay per request.
- **Why:** Scanning 1,000 container images once a day across 20 accounts and 3 Regions costs an estimated $3.17 per month in US East (N. Virginia), from the
  AWS Pricing Calculator estimate linked in the README Cost section (as of November 2026), and the most
  expensive option, one metric per image, is used only when you choose it.

**Guidance page:** AWS Lambda runs the scan once a day and bills only for its run time, and Amazon
DynamoDB on-demand capacity bills only for the requests each scan makes. By default the collector
publishes six Amazon CloudWatch metrics through the embedded metric format regardless of fleet
size, and per-image metrics are an opt-in, so you control the largest cost in the Guidance.

## Sustainability

- **What:** AWS Lambda, Amazon EventBridge
- **How:** EventBridge invokes the Lambda function once a day, so compute runs only for the scan and
  there is no idle infrastructure. The collector scans only the Regions you list.
- **Why:** The Guidance uses the minimum resources needed to keep track of your containers.

**Guidance page:** An Amazon EventBridge schedule invokes the AWS Lambda collector once a day, so
compute runs only while a scan is in progress and no infrastructure sits idle between scans. The
collector scans only the Regions you list, which keeps the resources used in proportion to your
SageMaker AI footprint.
