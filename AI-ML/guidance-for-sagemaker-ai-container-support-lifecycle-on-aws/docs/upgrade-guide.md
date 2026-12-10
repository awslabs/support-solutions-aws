# Upgrade guide: move outdated SageMaker containers to a supported image

This guide helps you act on what the Guidance reports. It takes you from a record marked `PAST_EOL`
or `RUNWAY` to an endpoint that runs a supported image, with a way back if the new image misbehaves.

The Guidance is read-only. It tells you which image to move to and never changes your endpoints.

> This is sample code and guidance, for non-production usage. You should work with your security
> and legal teams to meet your organizational security, regulatory and compliance requirements
> before deployment.

## What the report tells you

Each record in the collector output, the inventory report, and the alert email carries these fields.

| Field | Meaning |
|---|---|
| `band` | `PAST_EOL` (End of Patch (EOP) has passed), `RUNWAY` (EOP is within `AlertLeadDays`), `SUPPORTED`, or `UNKNOWN`. |
| `recommended_target` | The framework version to move to, for example `2.14.0`. |
| `recommended_image` | The full image URI to move to, in the same account and Region as the current image. |
| `source_type`, `source_name` | What runs the image: `endpoint`, `endpoint-shadow`, `inference-component`, or `cluster`, and its name. |

`recommended_image` is empty when the Guidance cannot pick one image with confidence. Examples are an
image whose tag does not say CPU or GPU, and a version that ships several tags for your hardware.
In that case, pick a tag for `recommended_target` from the
[available images list](https://aws.github.io/deep-learning-containers/reference/available_images/).
Prefer tags that end in `-sagemaker`, which the list marks for the SageMaker platform.

The image is chosen to match your current hardware: a CPU image maps to a CPU tag, and a GPU image maps
to a GPU tag. The recommended repository can differ from the one you use today. For example, current
PyTorch images are in the `pytorch` repository, not `pytorch-inference`.

## List what to upgrade

From the collector result, list the images that need action:

```bash
jq -r '.records[] | select(.band=="PAST_EOL" or .band=="RUNWAY")
  | [.band, .target_account, .target_region, .source_type, .source_name, .image_uri,
     (.recommended_image // "choose a tag for " + (.recommended_target // "?"))] | @csv' result.json
```

Work through the list in this order:

1. `PAST_EOL` first. These images no longer receive security patches.
2. Endpoints that serve safety guardrails, handle personal data, or sit on a critical path.
3. `RUNWAY` images, sorted by `days_to_eol`, smallest first.
4. `UNKNOWN` records. Open the `reason` and fix what it names, for example an image in your own registry.

## Checklist before you change anything

Complete this list for each endpoint. Check each item before you start the upgrade.

- [ ] Find the owner of the model and the endpoint, and agree on a change window.
- [ ] Run the new image in a non-production endpoint with the same model artifact, environment variables, and instance type. Send representative traffic and compare latency, errors, and output quality with the current image.
- [ ] Read the release notes for the new framework version. A version jump can change the Python version, the CUDA version, and library behavior. Retest your inference code, for example `inference.py` or a custom handler.
- [ ] Confirm that the instance type supports the CUDA version in the new image.
- [ ] Check capacity. A blue/green update runs a second fleet next to the current one, so you need quota for roughly twice the instances. A rolling update needs only one batch of extra instances.
- [ ] Check that your endpoint supports deployment guardrails. Marketplace containers and Inf1 instances fall back to a blue/green update with all traffic shifted at once and no bake period. Rolling updates do not support serverless or multi-variant endpoints. Guardrails apply to real-time and asynchronous endpoints.
- [ ] Create a CloudWatch alarm on the endpoint that fires on a bad rollout, for example `Invocation5XXErrors` or `ModelLatency`. SageMaker AI uses the alarm to roll back automatically.
- [ ] Keep the current model and endpoint configuration. Do not delete them until the new image has run well for a full business cycle.

## Upgrade a real-time endpoint

SageMaker AI updates an endpoint in place when you give it a new endpoint configuration. The safe
sequence is: create a model that uses the new image, create an endpoint configuration that uses the
new model, then update the endpoint with a deployment configuration that shifts traffic gradually and
rolls back on an alarm.

1. Create a new model with the same artifact, environment, and role as the current model, and the
   image set to `recommended_image`.
2. Create a new endpoint configuration that copies the current one and points at the new model. Keep
   the same variant names. A blue/green or rolling update fails if the variant names differ.
3. Call `UpdateEndpoint` with a deployment configuration:
   - `CANARY` shifts a small share of traffic first, then the rest. Use it for most endpoints.
   - `LINEAR` shifts traffic in equal steps. Use it when you want a slower rollout.
   - `ALL_AT_ONCE` is the fastest and the least safe.
   - A rolling update replaces instances in batches. Use it when you cannot get capacity for a second fleet.
4. Name the CloudWatch alarm in `AutoRollbackConfiguration`. If the alarm fires during the bake
   period, SageMaker AI returns traffic to the previous fleet.
5. Wait for the endpoint to reach `InService`, then check the endpoint metrics and your own quality
   checks.

The following script does steps 1 to 5 for an endpoint with one or more variants that each use a
single-container model. It is a starting point: read it, adapt it, and test it on a non-production
endpoint first.

```python
import time

import boto3

sm = boto3.client("sagemaker")

ENDPOINT = "my-endpoint"  # source_name from the report
NEW_IMAGE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch:2.14.0-cu133-amzn2023-sagemaker"  # recommended_image
ALARM = "my-endpoint-5xx"  # an existing CloudWatch alarm on this endpoint
STAMP = time.strftime("%Y%m%d%H%M")

old_config_name = sm.describe_endpoint(EndpointName=ENDPOINT)["EndpointConfigName"]
config = sm.describe_endpoint_config(EndpointConfigName=old_config_name)

# Fields that describe the model or the endpoint configuration but are not settings to copy.
MODEL_ONLY = {"ModelName", "ModelArn", "CreationTime", "DeploymentRecommendation", "ResponseMetadata"}
CONFIG_ONLY = {"EndpointConfigName", "EndpointConfigArn", "CreationTime", "ProductionVariants", "ResponseMetadata"}

new_models = {}


def new_model_for(model_name):
    """Copy a model with the new image, once per model."""
    if model_name not in new_models:
        model = sm.describe_model(ModelName=model_name)
        if "PrimaryContainer" not in model:
            raise SystemExit(f"{model_name} has several containers; update it by hand.")
        model["PrimaryContainer"]["Image"] = NEW_IMAGE
        name = f"{model_name[:48]}-{STAMP}"
        args = {k: v for k, v in model.items() if k not in MODEL_ONLY}
        sm.create_model(ModelName=name, **args)
        new_models[model_name] = name
    return new_models[model_name]


def swap(variants):
    out = []
    for variant in variants:
        if "ModelName" not in variant:
            raise SystemExit("This endpoint uses inference components; use the inference component steps.")
        out.append({**variant, "ModelName": new_model_for(variant["ModelName"])})
    return out


args = {k: v for k, v in config.items() if k not in CONFIG_ONLY}
if args.get("ShadowProductionVariants"):
    args["ShadowProductionVariants"] = swap(args["ShadowProductionVariants"])
new_config_name = f"{old_config_name[:48]}-{STAMP}"
sm.create_endpoint_config(EndpointConfigName=new_config_name, ProductionVariants=swap(config["ProductionVariants"]), **args)

sm.update_endpoint(
    EndpointName=ENDPOINT,
    EndpointConfigName=new_config_name,
    DeploymentConfig={
        "BlueGreenUpdatePolicy": {
            "TrafficRoutingConfiguration": {
                "Type": "CANARY",
                "CanarySize": {"Type": "CAPACITY_PERCENT", "Value": 10},
                "WaitIntervalInSeconds": 600,
            },
            "TerminationWaitInSeconds": 300,
            "MaximumExecutionTimeoutInSeconds": 3600,
        },
        "AutoRollbackConfiguration": {"Alarms": [{"AlarmName": ALARM}]},
    },
)
sm.get_waiter("endpoint_in_service").wait(EndpointName=ENDPOINT)
```

For a rolling update, replace `BlueGreenUpdatePolicy` with `RollingUpdatePolicy`, for example
`{"MaximumBatchSize": {"Type": "CAPACITY_PERCENT", "Value": 20}, "WaitIntervalInSeconds": 300}`.

The script does not handle models that use several containers, endpoints that use inference
components, or models packaged as a model package. Update those by hand.

## Upgrade an inference component

An inference component that names a model (`ModelName` in its specification) takes its image from
that model. Create a new model with the new image, as in the previous section, then update the
component to point at it. A component that sets the image itself (`Container` with `Image`) takes
the image from its own specification.

Describe the component, copy its specification, change the model name or the image, and update it with
a rolling update policy and an alarm. The following example changes the image of a component that sets
its own image:

```bash
aws sagemaker describe-inference-component --inference-component-name <name>

aws sagemaker update-inference-component --inference-component-name <name> \
  --specification '{
    "ComputeResourceRequirements": {"MinMemoryRequiredInMb": 8192, "NumberOfAcceleratorDevicesRequired": 1},
    "Container": {"ArtifactUrl": "s3://amzn-s3-demo-bucket/model.tar.gz", "Image": "<recommended_image>"}
  }' \
  --deployment-config '{
    "RollingUpdatePolicy": {"MaximumBatchSize": {"Type": "COPY_COUNT", "Value": 1}, "WaitIntervalInSeconds": 300},
    "AutoRollbackConfiguration": {"Alarms": [{"AlarmName": "<alarm>"}]}
  }'
```

Copy the compute resource requirements, environment variables, and artifact URL from the
`describe-inference-component` output. Use a current AWS CLI or SDK, because older versions do not
accept `--deployment-config` for inference components.

An adapter component runs inside its base component and does not appear in the report. Upgrade the base
component, then confirm that the adapters still load.

## Confirm the upgrade

1. Check the endpoint or component status:
   ```bash
   aws sagemaker describe-endpoint --endpoint-name <name> --query EndpointStatus
   ```
2. Check the image the endpoint runs:
   ```bash
   aws sagemaker describe-endpoint --endpoint-name <name> \
     --query "ProductionVariants[].DeployedImages[].ResolvedImage"
   ```
3. Watch error rate and latency for a full business cycle before you delete the old model and endpoint
   configuration.
4. Run the collector again, for example with `aws lambda invoke`, or wait for the next scheduled run. The
   record moves to `SUPPORTED`. The next alert email does not list the image.

## Roll back

If an alarm fires during the update, SageMaker AI rolls back on its own. If you find a problem
afterwards, call `UpdateEndpoint` again with the name of the previous endpoint configuration, which you
kept. For an inference component, update it back to the previous model or image.

## Keep up

A supported image is supported for a limited time. The Guidance alerts you `AlertLeadDays` before the
End of Patch (EOP) date of each image, so schedule the next upgrade when that alert arrives. Redeploy
the Guidance at least every 30 days, or turn on `EnableDataRefresh`, to receive new recommendations. See
[metadata-refresh.md](metadata-refresh.md).

## AWS documentation

| Topic | Link |
|---|---|
| Prebuilt SageMaker image support policy | [Support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html) |
| Available Deep Learning Containers images | [Available images](https://aws.github.io/deep-learning-containers/reference/available_images/) |
| Deployment guardrails overview | [Deployment guardrails](https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails.html) |
| Blue/green deployments and traffic shifting modes | [Blue/green deployments](https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails-blue-green.html) |
| Canary traffic shifting | [Canary](https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails-blue-green-canary.html) |
| Rolling deployments | [Rolling deployments](https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails-rolling.html) |
| Features that guardrails do not support | [Exclusions](https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails-exclusions.html) |
| `UpdateEndpoint` API | [UpdateEndpoint](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_UpdateEndpoint.html) |
| `CreateModel` API | [CreateModel](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_CreateModel.html) |
| `CreateEndpointConfig` API | [CreateEndpointConfig](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_CreateEndpointConfig.html) |
| `UpdateInferenceComponent` API | [UpdateInferenceComponent](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_UpdateInferenceComponent.html) |
