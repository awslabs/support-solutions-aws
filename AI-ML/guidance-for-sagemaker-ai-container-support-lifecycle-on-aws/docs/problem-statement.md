# Problem statement

Teams running inference on Amazon SageMaker AI use AWS Deep Learning Containers (DLCs) —
including the Large Model Inference (LMI) images built on Deep Java Library (DJL) — to serve models. Those
container images reach **End of Patch (EOP)** on a published schedule, after which they
stop receiving patches. Most teams have no way to see which of their live containers are
EOP, and find out only after an incident. This Guidance makes that visible and proactive.

## Why this matters

In priority order:

1. **Security and compliance.** Past-EOP DLCs stop receiving security, CUDA/driver, and
   library patches (see the [SageMaker pre-built container support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html)).
   The highest-impact case is a *security-critical* container being the most outdated —
   a content-safety guardrail or a personally identifiable information (PII) handling model running on an unpatched image. An
   unpatched container deciding what content is safe is an audit finding waiting to
   happen, and for a regulated workload it is a direct compliance exposure.

2. **Stability and outages.** Older container runtimes carry known defects that upstream
   has already fixed — worker hangs, broken process-pool crashes, memory leaks, and
   request-routing pathologies. Staying on an EOP image means knowingly running software
   whose failures are both known and already solved in a newer release.

3. **Silent drift at scale.** New deployments land on whatever image tag the template
   references, and nothing flags that it is stale. In practice the same logical endpoint
   ends up pinned to different container versions across accounts, with no consistency
   and no alarm — the fleet drifts quietly until something breaks.

## Why it is hard to track today

- **No AWS-native surface.** There is no AWS Trusted Advisor check, no AWS Health /
  Personal Health Dashboard (PHD) event, and no console EOP badge for DLC images. AWS
  Lambda, Amazon Elastic Kubernetes Service (Amazon EKS), and Amazon Relational Database Service
  (Amazon RDS) all surface end-of-patch for their runtimes/engines;
  SageMaker DLC containers do not.
- **EOP is a manual, per-tag lookup.** Determining a container's EOP date means
  cross-referencing each image tag against the published DLC release metadata and the
  support policy — there is nothing in the SageMaker console that shows a date.
- **The image is buried.** For inference-component (IC) endpoints the image tag sits
  several layers down (endpoint → inference component → model → image), and
  `DescribeEndpoint` can return null on the production variant, so a naive scan misses it
  entirely. HyperPod clusters hide the image in their instance groups.
- **Multi-account, multi-Region, multi-payer.** Images live across many accounts and
  Regions, behind region-specific DLC Amazon Elastic Container Registry (Amazon ECR) account IDs that are easy to misparse.
  There is no single pane of glass — you have to enumerate endpoints, inference
  components, and HyperPod clusters and resolve every tag yourself.

## How this Guidance solves it

| Pain point | Capability |
|---|---|
| No native surface / silent drift | A scheduled, cross-account scanner emits a `DaysToEOL` CloudWatch metric plus an Amazon EventBridge or Amazon Simple Notification Service (Amazon SNS) alert and an inventory view. |
| EOP is a manual per-tag lookup | Bundled DLC release metadata + the support-policy math auto-classify each image as Past-EOP / ≤90-day runway / supported. |
| Image buried in IC endpoints | The collector performs the endpoint → inference component → model → image resolution so buried tags are not missed. |
| Multi-account / Region drift | CloudFormation StackSets fan-out, with per-account detail and an org-level rollup in one dashboard. |
| Reactive (found after an outage) | An alert fires at roughly a 90-day runway before EOP, so teams upgrade *before* the defect or exposure lands. |
| No prioritization | Highest-risk containers are flagged first — guardrail and PII-handling models, and the largest fleets. |

## Outcome

Today a team discovers an EOP container only after it causes an incident, or through a
hand-built sweep that goes stale the moment it finishes. This Guidance turns that into a
scheduled, prioritized, ~90-day-runway alert across every account — the same proactive
end-of-patch lifecycle that AWS Lambda, Amazon EKS, and Amazon RDS already provide.

## Design goals

- **Best-practice, least-privilege, read-only.** Only `List*`/`Describe*` against
  SageMaker; the sole writes are the CloudWatch metric and the SNS alert.
- **Low cost.** A scheduled Lambda plus a bounded set of CloudWatch metrics; the metric
  strategy is tunable to keep custom-metric cardinality (the main cost lever) in check.
- **Proactive, not reactive.** Surface EOP with enough runway to preplan and upgrade
  ahead of the date, rather than discovering it during an incident.
