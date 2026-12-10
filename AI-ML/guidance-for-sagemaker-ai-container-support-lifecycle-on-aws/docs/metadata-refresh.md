# Metadata refresh

The End of Patch (EOP) verdict depends on the bundled release-date metadata being
accurate and current. This page documents what that data is, where it comes from, and how
to keep it fresh.

## What the data is

`src/eol/data/dlc_available_images.json` maps each framework (the Amazon Elastic Container Registry (Amazon ECR) repository name, e.g.
`djl-inference`, `pytorch`, `pytorch-inference`, `tensorflow-inference`) and version to its release
date. Per the [SageMaker prebuilt image support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html),
a container image stops receiving security patches when its support window ends, which is **365 days after its AWS Deep
Learning Containers (DLC) GitHub release date** where the policy gives no date of its own. A past-EOP image stays accessible. The
resolver computes:

```
EOP date = the published EOP date, when the DLC support policy lists the version
         = first release + support_months, when the data states a window in months (DJL-LMI: 6), otherwise
         = DLC release date + 365 days (a fallback estimate)
```

The AWS Deep Learning Containers [support policy](https://aws.github.io/deep-learning-containers/reference/support_policy/)
lists a GA date and an EOP date for each PyTorch and TensorFlow minor version. Those windows vary
(PyTorch Inference 2.6 is 517 days), so the published date wins. The policy does not list DJL-LMI.
The team that maintains DJL-LMI supports each release for six months, and a patch rebuild does not restart that
clock, so the data states `support_months: 6` for `djl-inference` and the clock starts at the first (`v1.0`) release.
When the policy table lists DJL-LMI, the published dates replace this estimate.

The authoritative input is the **DLC's** GitHub release date. Deep Java Library (DJL) Large Model Inference (LMI) images, DJL-LMI for
short, track `djl-serving`
releases closely, so those dates are used directly; PyTorch/TensorFlow lag upstream slightly,
so their upstream release dates are used as a documented proxy — refine to the exact DLC
release date where a verdict sits near an EOP boundary.

The file also carries:

- `snapshot_date` — when the data was last verified. The resolver's staleness guard treats
  the data as unusable once it is older than `MetadataMaxAgeDays` (default 30) and classifies
  affected images as **UNKNOWN**, never a false **SUPPORTED**.
- `published_tables_date`: when the two published tables below were last refreshed. A
  published-only refresh updates this and leaves `snapshot_date` alone, because it does not
  re-verify the release dates.
- `dlc_registry`: the AWS Deep Learning Containers registry account for each Region, from the
  [region availability page](https://aws.github.io/deep-learning-containers/reference/region_availability/).
  An image is judged only when its account matches the one listed for its Region. A Region that
  is not listed, or a missing table, leaves the image `UNKNOWN` with the reason `registry-unverified`.
- `published_support` per framework: GA and EOP dates keyed by minor version (`2.6`), from the
  support policy page. A patch release such as `2.6.3` uses its minor line.
- `latest_supported_version` per framework — the recommended upgrade target. Keep this at a
  version whose EOP is still in the future, so the tool never recommends a past-EOP target.
- `recommended_repository` and `recommended_tags` per framework: the image to move to. The refresh
  script writes them. The repository can differ from the framework key (`pytorch-inference` moves to
  `pytorch`).
- `sources` — the authoritative upstream project per framework.

A version that is **not** listed resolves to **UNKNOWN** (verify), which is the safe default.

## Sources of truth

**Which source decides a verdict.** The solution takes an image's EOP date from the first of these
that applies:

1. **The EOP date published in the AWS Deep Learning Containers
   [support policy](https://aws.github.io/deep-learning-containers/reference/support_policy/)**,
   for the PyTorch and TensorFlow versions it lists. This is the authority for those versions. It
   is specific to each version, and it differs from a flat 365 days for some of them (PyTorch
   Inference 2.6 is 517 days, and TensorFlow 2.20 is dated from its DLC GA, not from the upstream
   release). The page lists TensorFlow training and inference separately for some versions, and the
   Guidance reads only the inference rows.
2. **The framework's stated window in months**, for DJL-LMI (`support_months`, 6 months from the first release).
3. **The DLC release date plus 365 days**, as a fallback estimate per the
   [SageMaker prebuilt image support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html),
   for everything else that the support policy page does not list.

If the two pages ever disagree about a version, the published EOP date wins. The EOP date source on
each record (`eol_source`) shows which one applied, so a verdict can be traced to its page. An
image is also judged only when it comes from the AWS registry for its Region, from the
[region availability page](https://aws.github.io/deep-learning-containers/reference/region_availability/).

The table below lists where the release dates used for rule 2 come from.


| Framework (ECR repo) | Release dates from |
|---|---|
| `djl-inference` (DJL Serving, non-LMI tags) | `github.com/deepjavalibrary/djl-serving` releases and tags |
| `djl-inference` LMI tags (`lmi_releases`) | DLC GitHub releases: the first (`v1.0`) release of tag `v1.0-djl-<djl>-inf-lmi-<lmi>[-<cuda>]` at `github.com/aws/deep-learning-containers/releases?q=lmi`, UTC date |
| `pytorch-inference` | `github.com/pytorch/pytorch` releases, and the published EOP dates |
| `pytorch` (PyTorch 2.11 and later) | The published EOP dates only. This repository carries no release list |
| `tensorflow-inference` | `github.com/tensorflow/tensorflow` releases |

PyTorch 2.11 and later ship in the `pytorch` repository (for example `pytorch:2.14.0-cu133-amzn2023-sagemaker`),
not in `pytorch-inference`. An image in the older repository is recommended to move to the newest PyTorch release.

Which versions actually ship as SageMaker Deep Learning Containers is reconciled against the
AWS DLC available-images catalog (now per-image YAML under
`github.com/aws/deep-learning-containers/tree/main/docs/src/data/<repo>`).

**Keep recent historical versions, not just the currently-available ones.** A past-EOP image
stays accessible, so customers keep running versions that AWS has dropped from the catalog.
Those are exactly what the tool must flag as PAST_EOL — if they are not in the metadata they
resolve to UNKNOWN instead. So the list holds the current catalog versions (for SUPPORTED /
RUNWAY) plus recent historical versions (for PAST_EOL detection).

Known gap: DJL Serving 0.32/0.33/0.34 have no authoritative `djl-serving` release date, so
non-LMI images on them resolve to UNKNOWN. LMI images on them are dated by their LMI release
(`lmi_releases`), which is the DLC's own GitHub release, so they are covered. LMI 16.0.0 has no
listed `v1.0` release; its earliest listed release (`v1.1`, 2025-10-01) is used.

## How to refresh

Two parts: dates (automated) and the version list (manual reconciliation).

### 1. Refresh dates and the snapshot (automated)

```bash
python scripts/refresh_metadata.py --check            # report drift, write nothing
python scripts/refresh_metadata.py                    # update dates, tables, and snapshot_date
python scripts/refresh_metadata.py --published-only   # update only the registry and EOP tables
```

The script re-verifies the release date of every version already listed against its upstream
source and bumps `snapshot_date` to today. It also reads the registry and support policy pages
and updates `dlc_registry` and `published_support`. It fetches only `https://aws.github.io/`, and
it stops without writing if a page changes shape (for example, too few Regions, a malformed
account, or an EOP date before GA). It never adds or removes framework versions. Any version it
cannot resolve is reported so you can check it by hand.

### 2. Reconcile the version list (manual)

Dates alone are not enough — the list of versions must track what SageMaker actually offers:

1. Open the [available images](https://aws.github.io/deep-learning-containers/reference/available_images/) page
   for the inference containers you support. Check the repository names as well as the versions:
   a framework can move to a new repository, as PyTorch did at 2.11. An image in a repository that
   the data does not track is `UNKNOWN` with the reason `framework-not-tracked`.
2. Add any newly published DLC version to the right framework's `releases` map; the refresh
   script fills in its date on the next run (or add the date by hand from the upstream release).
3. Update `latest_supported_version` to the newest version whose EOP is still in the future.
   For a new LMI release, add its `v1.0` DLC GitHub release date to `lmi_releases` and update
   `latest_supported_lmi` (for example `0.40.0-lmi31.0.0`). `refresh_metadata.py` does not
   refresh LMI dates yet; they are set by hand.
4. Run `scripts/refresh_metadata.py`, then `make ci`, and commit. `make ci` fails if a recommended
   version has already reached its EOP date at the snapshot date, so a stale recommendation is caught.

## Cadence

Refresh at least every `MetadataMaxAgeDays` (default 30) so the data never trips the staleness
guard in normal operation.

### Refreshing the data

The shared data file in `awslabs/support-solutions-aws` is updated on a best-effort basis. This Guidance promises no
schedule for it, so check the `snapshot_date` in `src/eol/data/dlc_available_images.json` before you rely on it. Whoever
refreshes the data runs `make refresh-data`, runs `make ci`, reads the diff, and opens a pull request with the result. The
data is valid for `MetadataMaxAgeDays` (30 days) after its `snapshot_date`, so refresh it at least every three weeks.
Stacks that turn on `EnableDataRefresh` download the file from the default branch of `awslabs/support-solutions-aws`
unless you set `DataSourceUrl`, so a merged refresh reaches them within a week. If you need to control how fresh your
data is, [maintain the data yourself](#maintain-the-data-yourself).

The script does these things on its own:

- Re-verifies every release date against its upstream project.
- Re-reads the registry and published EOP tables.
- Adds each new DJL-LMI release, with the DJL Serving version it ships with, and recommends the newest.
- Moves the recommended PyTorch and TensorFlow version to the newest one in the catalog, when a
  published EOP date after today covers it.
- Records the image repository and tags of each recommended version (`recommended_repository` and
  `recommended_tags`), from the available images list. The collector picks one tag from them for each
  image, to fill `recommended_image`. A recommended version with no tag in the list goes under
  **Needs a person**.

It cannot decide these, so it lists them under **Needs a person** in the pull request:

- A new image repository in the catalog. An image in a repository that the data does not track is
  unknown. PyTorch moved to a new repository once, and the script found nothing, because it only
  checked what was already listed.
- A catalog version that no published EOP date covers.
- An LMI date that differs from the one already in the data. The existing date is kept.
- A DJL Serving version that has no release date.

**When you review the pull request,** read the data diff, because it decides security verdicts. Check
each item under **Needs a person**.

### Maintain the data yourself

Keep a copy of this Guidance in a repository you own, refresh the data on a schedule that you set, and point your
stack at your copy. Then your verdicts do not depend on someone else's schedule.

1. Fork `awslabs/support-solutions-aws`, or copy this folder into your own repository.
2. Add a scheduled job that runs the refresh, runs the checks, and opens a pull request for you to review. The data
   decides security verdicts, so keep the review step. The following GitHub Actions workflow is a starting point. GitHub
   runs workflows only from the top-level `.github/workflows` folder of a repository, so save it there. Remove the
   `defaults` block if the Guidance is at the top level of your repository, and change the path if you moved the folder.
   ```yaml
   name: Refresh data
   on:
     schedule:
       - cron: "17 6 * * 1"   # Mondays at 06:17 UTC
     workflow_dispatch:
   permissions: {}
   concurrency:
     group: refresh-data
     cancel-in-progress: false
   env:
     BRANCH: automation/refresh-data
   jobs:
     refresh:
       runs-on: ubuntu-latest
       timeout-minutes: 20
       permissions:
         contents: write
         pull-requests: write
       defaults:
         run:
           working-directory: AI-ML/guidance-for-sagemaker-ai-container-support-lifecycle-on-aws
       steps:
         - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
         - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
           with:
             python-version: "3.12"
         - run: |
             python -m pip install --upgrade pip
             pip install -r requirements-dev.txt
         - name: Refresh the data
           env:
             GITHUB_TOKEN: ${{ github.token }}
           run: python scripts/refresh_metadata.py --report-file "$RUNNER_TEMP/refresh-report.md"
         - name: Run the checks
           run: make ci
         - name: Open a pull request
           env:
             GH_TOKEN: ${{ github.token }}
           run: |
             set -euo pipefail
             git config user.name "github-actions[bot]"
             git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
             git switch -C "$BRANCH"
             git add src/eol/data/dlc_available_images.json
             if git diff --cached --quiet; then echo "Nothing changed."; exit 0; fi
             git commit --message "Refresh the End of Patch data"
             git push --force origin "$BRANCH"
             if [ "$(gh pr list --head "$BRANCH" --state open --json number --jq length)" = "0" ]; then
               gh pr create --head "$BRANCH" --title "Refresh the End of Patch data" \
                 --body-file "$RUNNER_TEMP/refresh-report.md"
             fi
   ```
   The job needs one repository setting: **Settings, Actions, General, "Allow GitHub Actions to create and approve
   pull requests"**. GitHub pauses scheduled workflows in a repository with no activity for 60 days, so start the job
   by hand in that case. Items that the report lists under **Needs a person** need your decision before you merge.
3. Deploy with `EnableDataRefresh=true` and set `DataSourceUrl` to the raw URL of the data file in your repository. The
   URL must start with `https://raw.githubusercontent.com/`.

If your repository is not on GitHub, run the same two commands (`make refresh-data` and `make ci`) in your own scheduler,
commit the result, and redeploy at least every 30 days.

### Checks you can run yourself

```bash
make refresh-data       # refresh the data file from its sources
make check-data-age     # offline: fails if the data is older than 21 days
python scripts/refresh_metadata.py --check   # shows what would change, and writes nothing
```

Run `make check-data-age` before you tag a release, so that you do not ship data that is close to
the limit. Each deployed stack carries the data it was built with. To pick up a refresh without redeploying, turn on
`EnableDataRefresh` (see below). Otherwise redeploy the stack; see the README for what that means for you.

## Refreshing a deployed stack

With `EnableDataRefresh=true`, the stack adds a private data bucket and a weekly function,
`eol-scanner-data-refresh`. The function downloads the data file from `DataSourceUrl`, validates it, and
writes it to `data/dlc_available_images.json` in the bucket. The collector (or each worker, in the
organization-wide stack) reads that file on every run and uses it when its `snapshot_date` is newer than the
bundled one.

The pull request that carries a refresh is the human check. A person reviews and merges it, and only then
does the file change at the source that the function downloads. The function adds its own checks, in
`src/eol/remote_data.py`:

- the schema version matches, and every date parses;
- `snapshot_date` is not in the future and not older than the bundled or the stored data;
- every framework in the bundled data is still present;
- the registry may gain Regions, but an account that the bundled data lists for a Region cannot change.
  A real change to a registry account needs a new release of the Guidance;
- the file is under 2 MB and comes from one HTTPS host with no redirects.

A file that fails a check is never stored, the function raises, and the `eol-scanner-data-refresh-failed`
alarm tells you. The scanner keeps using the data it has, and the staleness guard applies to it as usual.

This protects against corruption and against a changed file that is obviously wrong. It does not protect
against a source that publishes a plausible but wrong file, such as a changed EOP date. Point `DataSourceUrl`
at a fork that you control if you need to review every change before it reaches your stack.

## Why stale data fails closed

A false "supported" on a past-EOP container is this tool's worst failure mode. The staleness
guard deliberately degrades to UNKNOWN rather than report a confident verdict from data that
may have moved on. Keep the snapshot current so operators see real verdicts, not UNKNOWNs.
