# Sandbox validation test plan

This plan validates the collector end to end against live Amazon SageMaker AI resources in a
sandbox you own. The deterministic core (date resolution, End of Patch (EOP) math, and band
classification) is already covered by unit tests. This plan exercises the parts that only run
against real AWS APIs: discovery, cross-account access, metric emission, alerting, alarm delivery,
and the optional inventory report.

## Safety and scope

Read this section before you start. It is not optional.

- **Use synthetic test accounts you own.** Deploy and scan only in a sandbox account or a sandbox
  AWS Organization that belongs to you or your team. Never point the collector at a customer
  account or a production account.
- **No customer data.** Do not create resources named after a customer, and do not copy any
  customer model, image, or configuration into the sandbox. Every endpoint, model, and image in
  this plan is synthetic.
- **The collector is read only.** It calls only `list` and `describe` SageMaker AI APIs and
  `sts:AssumeRole`; it does not change your resources. The sensitive output is what it *produces*,
  not what it does.
- **Keep raw output inside the sandbox.** The inventory report, the state table, and the logs
  contain resource names, Amazon Resource Names (ARNs), and account IDs. Treat them as sensitive.
  Only aggregate, de-identified counts (for example, "N containers, X past EOP") leave the sandbox.
- **Mind the cost.** SageMaker AI endpoints bill for instance hours while they run. Use small
  instance types and delete every endpoint as soon as the run finishes (see Cleanup).
- **Commercial Regions only.** The solution targets the standard AWS partition. Do not test in
  GovCloud or China Regions.

## What you validate

A run gives each discovered container one of four bands:

| Band | Meaning |
| --- | --- |
| PAST_EOL | The image is past its EOP date. |
| RUNWAY | The image reaches EOP within the runway window (the `AlertLeadDays` parameter). |
| SUPPORTED | The image is within its patch window. |
| UNKNOWN | The solution cannot stand behind a verdict. The `reason` field says why. |

The EOP date comes from the date that the AWS Deep Learning Containers (DLC) support policy
publishes for a PyTorch or TensorFlow version. When the policy lists no date, as for DJL-LMI, the
EOP date is six months after the first release for DJL-LMI, or an estimate of the release date plus 365 days for
anything else. Each record's `eol_source` says which rule applied: `published-eol`, `release+6mo`, or
`release+365`.

An image gets a verdict only when its account matches the AWS DLC registry for its Region. Other
images are `UNKNOWN`, with one of these reasons:

| Reason | Meaning |
| --- | --- |
| `not-aws-dlc` | The image is in a registry that is not the AWS DLC registry for its Region. |
| `registry-unverified` | The Region has no registry listed in the bundled data. |
| `neuron-unverified` | AWS Neuron images follow a different support path. |
| `framework-not-tracked` | The framework is not in the bundled data. |
| `version-not-in-snapshot` | The framework is tracked, but this version has no date. |
| `stale-metadata` | The bundled data is older than `MetadataMaxAgeDays`. |
| `unparsed-image` | The image URI is not an Amazon ECR URI. |
| `no-image-found` | An inference component reports no image, so there is nothing to judge. The record shows its status. |

The run is correct when each of these holds:
- The band counts match the images you deployed.
- The `SageMaker/ContainerEOL` metrics appear.
- An alert fires for a band transition.
- An alarm notification reaches your email address.
- In the multi-account case, the collector reaches every member account.

## Prerequisites

- A sandbox AWS account you own, and permission to deploy the solution in your chosen hub Region.
- For the multi-account case, a sandbox AWS Organization and two or more member accounts you own.
- For the organization-wide variant (Step 6), a hub account that can call
  `organizations:ListAccounts`, such as the management account of your sandbox organization.
- The AWS Serverless Application Model (AWS SAM) CLI and Python 3.12 or later.
- The AWS Command Line Interface (AWS CLI), configured for the sandbox account.
- Permission to create SageMaker AI models and endpoints, and an Amazon ECR repository, in the
  sandbox.
- An email address you can use to confirm an Amazon Simple Notification Service (Amazon SNS)
  subscription.

## Step 1: Choose images for each outcome

The bundled data at `src/eol/data/dlc_available_images.json` holds everything the solution knows
about EOP dates. Use it to pick images whose result you can predict, and write the expected result
down before you deploy anything.

1. Look up the registry account for your Region in `dlc_registry`. Every DLC image URI starts with
   that account, for example `<account>.dkr.ecr.<region>.amazonaws.com/<repository>:<tag>`.
2. For a **PyTorch or TensorFlow** image, read the EOP date from `published_support` under the
   framework, keyed by minor version. A tag such as `2.6.3` uses the `2.6` entry.
3. For a **DJL-LMI** image, read the LMI release date from `lmi_releases` and add 6 calendar months.
4. Pick one image for each outcome you want to see:
   - **PAST_EOL:** an EOP date before today.
   - **SUPPORTED:** an EOP date more than `AlertLeadDays` away.
   - **RUNWAY (optional):** an EOP date within `AlertLeadDays` of today.
5. Confirm each tag exists in the
   [DLC available images list](https://aws.github.io/deep-learning-containers/reference/available_images/).
   An image past EOP stays available, so you can still deploy an old one.

Record the image Uniform Resource Identifiers (URIs) and the result you expect for each. Step 4
compares the scan to this list.

## Step 2: Create synthetic endpoints

For each image you chose, create a SageMaker AI model that references the image URI. Deploy each
model to an endpoint on a small instance type. Follow the SageMaker AI documentation for the model
and endpoint mechanics; this plan does not duplicate it. Two endpoints (one PAST_EOL, one SUPPORTED)
are enough for a first run.

The image URI attached to the model is what the collector resolves and classifies, so the image you
choose in Step 1 determines the band you expect.

Add these two optional endpoints to check behavior that unit tests cannot show against a real
account:

- **A shadow variant.** Create an endpoint configuration with one production variant and one shadow
  variant, each with its own model, and deploy it. Expect two records for this endpoint, with the
  source types `endpoint` and `endpoint-shadow`.
- **An image outside the AWS registry.** Create an Amazon ECR repository in the sandbox, and name it
  like a DLC repository, for example `djl-inference`. Push any small image you build yourself, then
  create a model and an endpoint that use it. The container does not need to serve traffic,
  because the collector reads the endpoint configuration and not its health. The endpoint may end
  in a failed state, which is fine for this check. Expect the band `UNKNOWN` with the reason
  `not-aws-dlc`, even though the repository name matches a DLC.

- **An inference component with a direct container image.** Create an inference component that names
  a container image and has no model. Expect one record with the source type
  `inference-component` and that image. The unit tests check this against the shape of the real API
  response, but no live account has confirmed it.
- **An inference component with no image.** Create an inference component, then read the scan while
  it is still being created. Expect `UNKNOWN` with the reason `no-image-found` and the status
  `Creating`, and then a real verdict once it is in service. Also create an adapter component on a
  base component, and confirm that the adapter has no record of its own while its base component
  does.

AWS Neuron images are covered by unit tests. Test one only if you already have Inferentia or
Trainium capacity in the sandbox. Expect `UNKNOWN` with the reason `neuron-unverified`.

## Step 3: Deploy the collector in the hub account

1. Build the application:
   ```bash
   sam build
   ```
2. Deploy it, and when AWS SAM prompts you, enter a stack name and accept the defaults:
   ```bash
   sam deploy --guided
   ```
   Set `ScanRegions` to the Regions where you created endpoints. Leave `ScanHubAccount` enabled so
   the collector scans the account it runs in. Leave `AlarmNotificationTopicArn` empty, so the
   stack creates its own alert topic.
3. On the Amazon SNS console, open the `eol-scanner-alerts` topic, create an email subscription for
   your address, and confirm it from the message you receive. An unconfirmed subscription receives
   nothing, which looks like a delivery failure.

## Step 4: Run the scan and read the results

1. On the AWS Lambda console, choose the collector function, and choose **Test** with an empty event
   to run the scan immediately rather than waiting for the schedule.
2. On the Amazon CloudWatch console, choose **Metrics**, and select the `SageMaker/ContainerEOL`
   namespace. Confirm the band counts match the expected results you wrote in Step 1.
3. Run the scan a second time, then change nothing. Confirm that no new alert arrives. An alert
   fires only when a container's band transitions into RUNWAY or PAST_EOL.
4. To check the inventory report, redeploy with `EnableHtmlInventory` set to `true`, run the scan,
   and confirm the report lands in the private Amazon Simple Storage Service (Amazon S3) inventory
   bucket. The bucket blocks public access by default; download the report from the console. For
   each row, check:
   - **EOP date source** is `published-eol`, `release+6mo`, or `release+365`, as you expected.
   - **Found via** is `both` for each endpoint, because the running image and its configured model
     should agree. Any `model` or `deployed-image` value is a finding: record whether the endpoint
     was updating, and whether an endpoint that hosts inference components reports a running image
     at all, which the API documentation does not say.
   - **Why unknown** names the reason for every `UNKNOWN` row, and is empty for the others.
   - The image outside the AWS registry has no recommended target.
5. Test that an alarm notification is delivered. The stack encrypts its alert topic with a
   customer managed key, because CloudWatch alarms cannot publish to a topic that uses the AWS
   managed key. Force the dead-letter queue alarm into the alarm state:
   ```bash
   aws cloudwatch set-alarm-state --alarm-name eol-scanner-dlq-not-empty \
     --state-value ALARM --state-reason "Delivery test"
   ```
   Confirm that an email arrives. Then open the alarm's **History** tab on the CloudWatch console
   and check for a message that starts "Successfully executed action". If you see "does not have
   authorization to access the SNS topic encryption key", the key policy is wrong; stop and record
   it. The alarm returns to its real state at the next evaluation.

## Step 5: Validate cross-account access

1. In each sandbox member account, deploy the read-only spoke role from
   `deployment/spoke-role.yaml`. Set `HubCollectorRoleArn` to the collector role ARN from the hub
   stack output, and set `ExternalId` to the same value you gave the hub stack.
2. Redeploy the hub stack with `SpokeRoleArns` set to the member-account role ARNs, `ExternalId`
   set to your shared value, and `AllowedSpokeRoleArnPattern` scoped to the spoke role name.
3. Run the scan, and confirm on the CloudWatch metrics that the counts now include the endpoints in
   the member accounts.

## Step 6: Validate the organization-wide variant

The organization-wide variant (`template-organization.yaml`) scans many accounts and Regions in
parallel with AWS Step Functions. Run this step after the single-account and cross-account runs
pass. The band math and the `SageMaker/ContainerEOL` metric namespace are identical, so you compare
the same counts.

1. Delete the single-account stack from Steps 3 to 5 if it is in the same account and Region. Both
   templates create resources with fixed names, such as the `eol-scanner-state` table and the
   `eol-scanner-alerts` topic, so the two stacks cannot coexist there. Deploy the organization-wide
   stack in a different Region or account if you want to keep both. Then build the organization-wide
   template:
   ```bash
   sam build --template-file template-organization.yaml
   ```
2. Deploy it in the hub account, and when AWS SAM prompts you, enter a stack name and set these
   parameters:
   - `ScanRegions`: the Regions where you created endpoints.
   - `ExternalId`: a value you also give the spoke roles.
   - `OrgOuId`: optional. Set it to a sandbox organizational unit (OU) to limit discovery. Leave it
     empty to scan every active account.
   - `MaxConcurrency`: keep the default, or lower it for a small sandbox. Note the value you set.
   - `ToleratedFailurePercentage`: keep the default of 25.
   ```bash
   sam deploy --guided
   ```
   The worker function reserves concurrency equal to `MaxConcurrency`. If the deploy fails with a
   reserved-concurrency error, check the Lambda concurrency quota for the account, then lower
   `MaxConcurrency` or request a quota increase.
3. Subscribe and confirm your email address on the new `eol-scanner-alerts` topic, as in Step 3.
4. Get the worker role ARN. The spoke role trusts this role, and AWS SAM generates its name, so
   read it after the deploy:
   ```bash
   aws lambda get-function-configuration --function-name eol-scanner-worker --query Role --output text
   ```
5. In each member account, deploy `deployment/spoke-role.yaml` with `HubCollectorRoleArn` set to
   the worker role ARN from the previous step and `ExternalId` set to the value you gave the hub
   stack. If you recreate the hub stack, the worker role ARN changes, so update the spoke stacks.
6. Start the state machine. Use the `StateMachineArn` output from the hub stack:
   ```bash
   aws stepfunctions start-execution --state-machine-arn <StateMachineArn>
   ```
7. On the AWS Step Functions console, open the execution and check three things:
   - The execution succeeds. This is the first time the state machine runs in an account, so
     record any error from the first state that fails.
   - The Distributed Map succeeds, and the number of processed items equals the number of accounts
     multiplied by the number of Regions you configured, including the hub account.
   - The Map Run shows the maximum concurrency you set. The state machine reads it from the
     discovery step as a number, so a wrong value here means the numbers are not reaching the Map.
8. On the CloudWatch console, confirm the `SageMaker/ContainerEOL` counts match what you saw in
   Steps 4 and 5.

The results bucket holds the target list and per-target results for each run under
`runs/<run id>/`. Treat it like the inventory report: keep it inside the sandbox.

### Check how a run handles failures

These two checks show what the failure handling does. Do the first one. The second is optional,
because it changes the deployed function and you must restore it afterward.

**An unreachable member account.** Give one spoke role a different `ExternalId` than the hub stack,
then start the state machine again. Expect these results:
- The execution still succeeds, and the other accounts still report.
- The `FailedTargets` metric equals the number of Regions you scan in that account.
- The failed target shows no images in the inventory report.

**A failed run.** On the Lambda console, open the `eol-scanner-worker` function, and set its
`ALERT_LEAD_DAYS` environment variable to `abc`. The worker parses this value first, so every
worker raises an unhandled error. That is a worker crash, not a recorded scan failure, so it
exercises the retries and the tolerance setting. Start the state machine and expect these results:
- The workers retry, then the Map fails because more than 25 percent of targets crashed.
- The execution ends in the failed state, and no new metrics appear for that run.
- Within about ten minutes, the `eol-scanner-fanout-run-failed` alarm goes to the alarm state and
  an email arrives.

If the run succeeds instead, record that, because it means worker crashes are not failing the Map
as designed. When you finish, run `sam deploy` again to restore the environment variable, because
the console edit makes the stack differ from its template.

## Step 7: Capture results for the post

From the CloudWatch metrics, record only **aggregate, de-identified** counts: the total number of
containers scanned, how many fell in each band, and the account and Region spread (for example,
"20 accounts, 3 Regions"). Do not copy endpoint names, ARNs, account IDs, or the inventory report
into any public artifact or into the shared project workspace. If you publish a number, label it as
a sandbox result.

Also record, in your private notes, which expected results held and which did not. A result that
differs from what you wrote in Step 1 is a finding, not a failure of the plan.

## Cleanup

To stop charges and remove the synthetic data:

1. Delete every endpoint, endpoint configuration, and model you created in Step 2, including the
   shadow variant endpoint and the endpoint that uses your own image. Delete the Amazon ECR
   repository you created.
2. Empty the inventory bucket and the results bucket, including all object versions, because both
   buckets are versioned and CloudFormation cannot delete a bucket that still holds objects. Then
   delete the hub stack:
   ```bash
   sam delete
   ```
   Deleting the stack schedules the alert topic's encryption key for deletion. AWS removes it after
   a waiting period, which is 30 days by default.
3. In each member account, delete the spoke-role stack.
4. If you changed the worker function's environment variable in Step 6, deleting the stack removes that change.
