# Architecture steps

The reference architecture diagram is `assets/images/guidance-architecture.png`. It is built on the
official AWS Guidance reference-architecture template and the AWS Architecture Icons. The editable
source is kept outside this repository, so a reader can review the rendered diagram here.

## Steps as they appear on the slide

These match the numbered callouts and become the "How it works" section of the Guidance page.
The style guide asks for steps of no more than 30 words, in Arial 10 pt.

1. An Amazon EventBridge schedule invokes the collector AWS Lambda function in the hub account once
   a day for the configured accounts and Regions.
2. The function assumes, through AWS Security Token Service (AWS STS), a read-only AWS Identity and
   Access Management (IAM) role that AWS CloudFormation StackSets pre-deploys to each member
   account.
3. The function lists Amazon SageMaker AI endpoints, inference components, and HyperPod clusters,
   and reads each container image URI where available.
4. The function reads release data that an optional weekly AWS Lambda function refreshes in an
   encrypted Amazon Simple Storage Service (Amazon S3) bucket, and classifies each container's End
   of Patch status.
5. The function publishes the results as Amazon CloudWatch metrics.
6. The function compares each image's status with its previous status in encrypted Amazon DynamoDB,
   and alerts the operations team through Amazon Simple Notification Service (Amazon SNS) when it
   changes.
7. Optionally, the function writes HTML and CSV inventory reports to a private, encrypted Amazon S3
   bucket.
8. If a run fails, the event goes to an encrypted Amazon Simple Queue Service (Amazon SQS) dead-
   letter queue, and an Amazon CloudWatch alarm on queue depth notifies Amazon SNS.
## Longer descriptions (for the README overview)
These are the same text as the numbered list in the README Architecture section.
1. An Amazon EventBridge schedule (default once a day, set by `ScheduleExpression`) invokes the
   collector AWS Lambda function in the hub account.
2. For each member account, the function assumes a read-only AWS Identity and Access Management
   (IAM) spoke role through AWS Security Token Service (AWS STS), passing an `ExternalId`. You
   deploy the spoke role to member accounts with AWS CloudFormation StackSets. In single-account
   mode, the function scans its own account and skips this step.
3. In each Region listed in `ScanRegions`, the function lists SageMaker AI endpoints, inference
   components, and HyperPod clusters, and resolves each one to its container image URI. For an
   endpoint it reads both the production variants and the shadow variants, because a shadow variant
   runs a real container on replicated traffic. It reads each image two ways and cross-checks them:
   the images the endpoint reports as running, and the model that its endpoint configuration points
   to. A resource that reports no image is recorded as unknown, with the reason. All SageMaker calls
   are read-only (`List*` and `Describe*`).
4. The function parses each DLC image URI into framework and version, and computes its EOP date
   from a snapshot of DLC release metadata, bundled in the function and, when you turn on
   `EnableDataRefresh`, refreshed every week by a second AWS Lambda function that stores it in a
   private, encrypted Amazon S3 bucket. It classifies each container as past EOP,
   within the alert window (`AlertLeadDays`, default 90 days), supported, or unknown, and records
   the recommended upgrade target and image.
5. The function publishes the results to Amazon CloudWatch as metrics. The `MetricStrategy`
   parameter controls how many custom metrics are created.
6. The function compares each container's status with the previous run, stored in an Amazon
   DynamoDB table. When a container moves into the alert window or past EOP, it publishes one
   notification to an encrypted Amazon Simple Notification Service (Amazon SNS) topic, which
   emails the operations team. The email opens with the location of the full report.
7. Optionally (`EnableHtmlInventory`), the function writes an HTML report and a CSV file to a private
   Amazon Simple Storage Service (Amazon S3) bucket with Block Public Access turned on and AWS Key
   Management Service (AWS KMS) encryption.
8. If a whole run fails, the invocation goes to an Amazon Simple Queue Service (Amazon SQS)
   dead-letter queue, and a CloudWatch alarm on the queue depth notifies the same SNS topic.
