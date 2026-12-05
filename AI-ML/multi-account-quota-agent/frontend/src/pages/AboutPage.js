// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// About: the three questions a customer asks first, what Multi-Account Quota Agent does, and its known limits.
import Alert from '@cloudscape-design/components/alert';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import ModelPanel from '../components/about/ModelPanel';
import PluginsPanel from '../components/about/PluginsPanel';
import TextContent from '@cloudscape-design/components/text-content';

// Each answer is a few [lead, text] points and the document in the repository that has the detail (shown as text, not a link).
// No cost figure is printed here: the numbers are in docs/COST_ESTIMATE.md, which is where they are measured and kept current.
const CUSTOMER_QUESTIONS = [
  {
    id: 'multi-account',
    question: 'Where does Multi-Account Quota Agent fit in an enterprise with many accounts and organizations?',
    points: [
      ['One hub per environment', 'the hub holds the console, the API and the audit data.'],
      ['One read-only spoke role per account', 'you deploy it with CloudFormation, a StackSet or the console. Nothing else is installed in the account.'],
      [
        'Account, organization or delegated administrator',
        'register one account id, an organization id (o-...), or use a delegated administrator account that already has delegated permissions. The hub imports the member accounts. Each member still needs the read-only role, which a StackSet can roll out.',
      ],
      [
        'One ExternalId per account, or one per organization',
        'the external id is not a secret; the role trusts only the hub roles by ARN and account. The hub generates it when an approver registers the account or the organization and shows it once.',
      ],
      ['Per-user access by Cognito group', 'each account lists the groups that may use it, and approvers see every registered account.'],
      ['The person is named in CloudTrail', "the hub names each role session after the actor's Cognito sub (qs- followed by its first 20 characters), so the account's own CloudTrail shows who asked."],
    ],
    docs: 'docs/MULTI_ACCOUNT.md',
  },
  {
    id: 'cost',
    question: 'What does it cost to host in my account?',
    points: [
      ['Two parts', 'a fixed monthly infrastructure cost, which you pay whether or not anyone uses the console, and a model cost for each answer, which grows with use.'],
      ['A list-price estimate under each answer', 'Chat shows it under each reply when the model has a price. It is input tokens x input price + output tokens x output price + cache read tokens x cache read price + cache write tokens x cache write price. For a model without a price, Chat says that the price is not set.'],
      ['Spend is capped per user', 'a daily request cap and a daily token cap apply to each user. An alarm and a monthly budget notify you when spend is high; they do not stop anything.'],
      ['Where the numbers are', 'the fixed cost and the per-answer cost, and how each was measured or modelled, are in the document below. They are not repeated here, so this page cannot disagree with it.'],
    ],
    docs: 'docs/COST_ESTIMATE.md',
  },
  {
    id: 'audit',
    question: 'How is every action tracked, and where is the data stored?',
    points: [
      ['Who, what, when and from where', 'every record holds the Cognito sub, email and groups of the caller, the action and its outcome, a UTC time, the source IP address, the request ID and a correlation ID that ties together everything one request did. The correlation ID is the trace ID under each answer.'],
      ['Append-only', 'the application role can add records, and an explicit IAM deny blocks updates and deletes on the audit table.'],
      ['Where it is stored', 'a DynamoDB audit table in your account with point-in-time recovery, and an archive in an S3 bucket with Object Lock. Retention is a deployment parameter.'],
      ['Prompts are not stored as text', 'by default a prompt and an answer are kept as a hash and a length.'],
      ['See it yourself', 'choose View audit trail on any answer in Chat or on any run. You see your own records; approvers see every record of a request.'],
    ],
    docs: 'docs/AUDIT.md',
  },
];

const CAPABILITIES = [
  ['Live scan', 'reads recent usage from CloudWatch when you ask, in every account and Region you select. The list of quotas and their limits comes from Service Quotas through a cache that the scheduled fleet scan keeps warm; an entry stays fresh for 4 hours by default and the scan, which runs every 3 hours by default, refreshes it.'],
  ['Many accounts', 'the hub assumes a read-only role in each account you register and in each member account of a registered organization. Who may use which account is checked for every request, and CloudTrail in that account names the person who asked.'],
  ['Forecast', 'fits a straight line to 14 days of hourly usage and reports days to exhaustion, a confidence label and a p10/p90 sensitivity band.'],
  ['What-if', 'checks a planned change, such as launching instances, against the related quota before you make it.'],
  ['Cause lookup', 'lists the principals behind recent CloudTrail API calls for the quotas closest to their limits. In member accounts that the organization onboarding stack rolls out, it is off unless that stack was deployed with EnableDiagnosticReads set to true.'],
  ['Fleet scan', 'a scheduled scan of the services, accounts and Regions of the workloads that are switched on. By default the All accounts workload covers the default services in every account that is not disabled and not waiting for its role. The scan makes at most a few model calls a day, however many quotas are near their limits, and sends new findings to the notifiers you configure.'],
  ['Workloads', 'a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan, so a dashboard survives a reload.'],
  ['Gated increases', 'increase requests are off by default. They need an environment flag, membership of the approvers group, an explicit confirmation, a 5x cap (not checked for a quota whose current value is 0) and a duplicate check, and the audit record is written before the request is sent.'],
  ['Audit', 'every question, run, increase request, and account, organization and workload change is recorded as an append-only event with the caller, a correlation ID and the tools used. Prompts and answers are stored only as hashes and lengths by default. Events are also archived to S3 with Object Lock. View audit trail on an answer or a run shows them.'],
  ['Model', 'you choose the model with the ModelId parameter; the cost estimate is shown only for models with a known price.'],
  ['Cost', 'each answer shows a list-price cost estimate when the model has a price. Daily request and token limits per user and prompt caching limit what is spent; an alarm and a budget notify you but do not stop anything.'],
];

// The known limitation, word for word the sentence of the published documents.
export const KNOWN_LIMITATION =
  'Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in docs/SERVICES.md before you rely on Multi-Account Quota Agent for it.';

const GOOD_TO_KNOW = [
  ['Services without quota data', KNOWN_LIMITATION],
  'Accounts are read through a role you deploy in each account. A user sees only the accounts their groups allow.',
  'Cost Explorer integration and root-cause classification are not built.',
  'p10/p90 is a sensitivity band on the slope, not a statistical interval.',
  'The audit record of each of your pipeline runs is kept for the audit retention period, and the step data behind a run for 30 days, so an older run can be listed without its details.',
  'The chat you see is kept in this browser tab only. The conversation the agent needs for follow-up questions is kept on the server for 24 hours by default, and Clear chat or signing out deletes it.',
  'AI-generated answers can be wrong. Check important numbers in the Service Quotas console.',
];

export default function AboutPage() {
  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="An AI agent that reads your Service Quotas and CloudWatch usage, answers questions about them and runs a five-step check."
        >
          About Multi-Account Quota Agent
        </Header>
      }
    >
      <SpaceBetween size="l">
        {CUSTOMER_QUESTIONS.map(({ id, question, points, docs }) => (
          <Container key={id} header={<Header variant="h2">{question}</Header>}>
            <TextContent>
              <ul>
                {points.map(([lead, text]) => (
                  <li key={lead}>
                    <strong>{lead}:</strong> {text}
                  </li>
                ))}
              </ul>
              <p>
                Documentation: <code>{docs}</code> in the repository.
              </p>
            </TextContent>
          </Container>
        ))}

        <Container header={<Header variant="h2">What it does</Header>}>
          <TextContent>
            <ul>
              {CAPABILITIES.map(([label, text]) => (
                <li key={label}>
                  <strong>{label}:</strong> {text}
                </li>
              ))}
            </ul>
          </TextContent>
        </Container>

        <ModelPanel />

        <PluginsPanel />

        <Alert type="info" header="Good to know">
          <TextContent>
            <ul>
              {GOOD_TO_KNOW.map((item) =>
                Array.isArray(item) ? (
                  <li key={item[0]}>
                    <strong>{item[0]}:</strong> {item[1]}
                  </li>
                ) : (
                  <li key={item}>{item}</li>
                )
              )}
            </ul>
          </TextContent>
        </Alert>
      </SpaceBetween>
    </ContentLayout>
  );
}
