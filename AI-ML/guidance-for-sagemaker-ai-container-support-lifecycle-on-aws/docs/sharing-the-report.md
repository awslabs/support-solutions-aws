# Share the report with your stakeholders

When you set `EnableHtmlInventory` to `true`, each run writes the inventory to a private Amazon S3 bucket as an
HTML report and as a CSV file. This page shows how to put it in front of the people who need it without
making it public.

The bucket name is `eol-scanner-inventory-<account-id>-<region>`. Each run writes four objects:

| Object | Use |
|---|---|
| `inventory/latest/eol-inventory.csv` | The newest results, in a spreadsheet. The name never changes, so you can bookmark it. |
| `inventory/latest/eol-inventory.html` | The newest results, to read in a browser. |
| `inventory/<yyyy>/<mm>/<dd>/eol-inventory-<timestamp>.csv` | A dated copy of each run. |
| `inventory/<yyyy>/<mm>/<dd>/eol-inventory-<timestamp>.html` | A dated copy of each run. |

The bucket is versioned, so earlier versions of the `latest` objects stay available.

## What each audience needs

| Audience | What to give them |
|---|---|
| Leadership | The alert email. It opens with the report location, then the fleet counts and the five most urgent containers, each with its recommendation. |
| Model and endpoint owners | The CSV, filtered by `target_account` or `source_name`. `recommended_image` is the image to move to. |
| Platform and operations | The HTML report, and the `ImageCount` metric in CloudWatch. |

## Give read-only access to the report prefix

Grant stakeholders access to the bucket instead of sending the file. Attach this policy to an IAM Identity
Center permission set or to an IAM role. Replace the bucket name:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadTheReports",
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::eol-scanner-inventory-123456789012-us-east-1/inventory/*"
    },
    {
      "Sid": "ListTheReports",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::eol-scanner-inventory-123456789012-us-east-1",
      "Condition": { "StringLike": { "s3:prefix": "inventory/*" } }
    }
  ]
}
```

A stakeholder then downloads the file in the S3 console, or with the AWS CLI:

```bash
aws s3 cp s3://eol-scanner-inventory-123456789012-us-east-1/inventory/latest/eol-inventory.csv .
```

The bucket uses the AWS managed key for Amazon S3, so only principals in the account that owns the bucket can
read it. For a reader in another account, copy the file to a bucket in that account.

## Share a single file for a short time

To share one file with someone who has no access, create a presigned link and set the shortest expiry that
works:

```bash
aws s3 presign s3://eol-scanner-inventory-123456789012-us-east-1/inventory/latest/eol-inventory.csv \
  --expires-in 3600
```

Anyone who holds the link can read the file until it expires. The report lists account IDs, endpoint names,
and image URIs, so send the link only to the person who needs it, and not to a channel. A link that you sign
with temporary credentials stops working when those credentials expire, even if the expiry you set is longer.

## Open the CSV in a spreadsheet

Open the file in Excel or Google Sheets. The collector writes one row per image, most urgent first, and starts
any value that could run as a formula (it begins with `=`, `+`, `-`, or `@`) with an apostrophe. Numbers such as
`days_to_eol` stay numbers, so you can sort and filter on them.

## What not to do

- Do not make the bucket public, and do not put it behind a website or CloudFront distribution without an
  authentication layer first. The report is operational data about your accounts.
- Do not subscribe an address to the alert topic unless that person may see account IDs and endpoint names,
  because the email contains them.
