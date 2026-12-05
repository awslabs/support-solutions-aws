// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Add organization wizard: (1) the organization and where it is read, (2) the scope and the defaults, which
// registers the organization with nothing imported yet, (3) the external ID, shown once, and the commands that deploy the
// roles, (4) a dry run that counts the accounts ("Check accounts") and the import that creates them.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import ExpandableSection from '@cloudscape-design/components/expandable-section';
import Header from '@cloudscape-design/components/header';
import LiveRegion from '@cloudscape-design/components/live-region';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Wizard from '@cloudscape-design/components/wizard';
import {
  EMPTY_ORGANIZATION_FORM,
  ORGANIZATIONS_OFF_TEXT,
  buildOrganizationBody,
  dryRunSummary,
  importCount,
  isSyncActive,
  syncState,
  validateOrganization,
} from '../../lib/accounts';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchOus, registerOrganization, verifyOrganization } from '../../lib/endpoints';
import { formatNumber, plural } from '../../lib/format';
import CodeBlock from '../chat/CodeBlock';
import AnnouncedAlert from '../shared/AnnouncedAlert';
import { OrganizationDetailsFields, OrganizationScopeFields } from './OrganizationFields';
import useOrgSync, { SYNC_TIMEOUT_TEXT } from './useOrgSync';

const STACK_INSTANCES_COMMAND = `aws cloudformation list-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke --query "length(Summaries[?Status=='CURRENT'])"`;
export const lostIdCommand = (orgId) =>
  `aws ssm get-parameter --with-decryption --name "<ExternalIdParameterPrefix output>${orgId}/external-id" --query Parameter.Value --output text`;

const wizardStrings = (nextButton) => ({
  stepNumberLabel: (stepNumber) => `Step ${stepNumber}`,
  collapsedStepsLabel: (stepNumber, stepsCount) => `Step ${stepNumber} of ${stepsCount}`,
  skipToButtonLabel: (step) => `Skip to ${step.title}`,
  navigationAriaLabel: 'Steps',
  cancelButton: 'Cancel',
  previousButton: 'Previous',
  nextButton,
  submitButton: 'Done',
  optional: 'optional',
});

function VerifyResult({ result }) {
  if (!result) return null;
  return result.ok ? (
    <Alert type="success" header="The organization could be read" statusIconAriaLabel="Success">
      Multi-Account Quota Agent assumed the reader role and listed the organization.
    </Alert>
  ) : (
    <Alert type="warning" header="The organization could not be read yet" statusIconAriaLabel="Warning">
      {result.message ? `${result.message} ` : ''}Deploy the stack with the command above, then select Verify.
    </Alert>
  );
}

function Command({ title, code, copyText }) {
  return (
    <SpaceBetween size="xs">
      <Box variant="awsui-key-label">{title}</Box>
      <CodeBlock code={code} language="sh" />
      <CopyToClipboard variant="button" textToCopy={code} copyButtonText={copyText} copySuccessText="Command copied" copyErrorText="Command failed to copy" />
    </SpaceBetween>
  );
}

// The progress of a sync in words, announced politely to screen readers.
function SyncProgress({ organization, timedOut }) {
  const state = syncState(organization);
  const text = `Sync ${organization.sync.status}${organization.sync.phase ? `: ${organization.sync.phase}` : ''}`;
  return (
    <SpaceBetween size="xs">
      <StatusIndicator type={state === 'error' || state === 'interrupted' ? 'error' : isSyncActive(organization) ? 'in-progress' : 'success'}>{text}</StatusIndicator>
      <LiveRegion>{text}</LiveRegion>
      {timedOut && (
        <Alert type="warning" statusIconAriaLabel="Warning">
          {SYNC_TIMEOUT_TEXT}
        </Alert>
      )}
    </SpaceBetween>
  );
}

/**
 * @param {string} orgId The organization id entered in the Add dialog.
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 * @param {Function} onClose Called when the wizard is cancelled or finished.
 * @param {Function} onChanged Called after the organization or its accounts changed, so the lists can refresh.
 */
export default function AddOrganizationWizard({ orgId, notify, onClose, onChanged }) {
  const [step, setStep] = useState(0);
  const [form, setForm] = useState(EMPTY_ORGANIZATION_FORM);
  const [errors, setErrors] = useState({});
  const [registering, setRegistering] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [registration, setRegistration] = useState(null);
  const [organization, setOrganization] = useState(null);
  const [verifyResult, setVerifyResult] = useState(null);
  const [verifying, setVerifying] = useState(false);
  const [ous, setOus] = useState([]);
  const saved = useRef('');
  const external = useRef('');

  const changed = useCallback(
    (latest) => {
      setOrganization(latest);
      if (onChanged) onChanged(latest);
    },
    [onChanged]
  );
  const sync = useOrgSync(organization, changed);

  const body = useMemo(() => buildOrganizationBody(form), [form]);
  const dirty = JSON.stringify(body) !== saved.current;

  // The first successful registration returns the external ID once; it is kept for the rest of the wizard.
  const register = async () => {
    const found = validateOrganization(orgId, form);
    setErrors(found);
    if (Object.keys(found).length > 0) return false;
    if (registration && !dirty) return true;
    setRegistering(true);
    setSubmitError('');
    try {
      const result = await registerOrganization(orgId, body);
      saved.current = JSON.stringify(body);
      if (result.externalId) external.current = result.externalId;
      setRegistration({ ...result, externalId: external.current });
      setOrganization(result.organization);
      setVerifyResult(result.verify);
      // The first registration of this wizard says whether the organization was new. Registering it again after a change of scope
      // is the wizard's own update, which the API also answers with created false.
      if (!registration) {
        if (result.created) notify({ type: 'success', content: `${form.alias.trim()} was registered. Deploy the roles, then check the accounts.` });
        else notify({ type: 'warning', content: `${form.alias.trim()} was already registered. Its configuration was replaced with what you entered; open Edit on the Organizations tab to review it.` });
      }
      if (onChanged) await onChanged(result.organization);
      return true;
    } catch (err) {
      // Only the refusal for a switched-off feature gets the instruction; the other 409s (limit, removal in progress) have their own text.
      setSubmitError(err && err.status === 409 && (!err.code || err.code === 'organizations_disabled') ? ORGANIZATIONS_OFF_TEXT(orgId) : friendlyNetworkMessage(err));
      return false;
    } finally {
      setRegistering(false);
    }
  };

  const verify = async () => {
    setVerifying(true);
    try {
      const result = await verifyOrganization(orgId);
      setVerifyResult(result.verify);
      if (result.organization) changed(result.organization);
    } catch (err) {
      setVerifyResult({ ok: false, message: friendlyNetworkMessage(err) });
    } finally {
      setVerifying(false);
    }
  };

  const handleNavigate = async ({ detail }) => {
    const target = detail.requestedStepIndex;
    if (detail.reason === 'next') {
      if (step === 0) {
        const found = validateOrganization(orgId, form);
        const stepOne = { alias: found.alias, discoveryAccountId: found.discoveryAccountId };
        setErrors(Object.fromEntries(Object.entries(stepOne).filter(([, value]) => value)));
        if (stepOne.alias || stepOne.discoveryAccountId) return;
      } else if (step === 1) {
        if (!(await register())) return;
      }
    }
    setStep(target);
  };

  // After a dry run the organizational units become available to the scope step.
  const checked = organization && organization.sync.status && !isSyncActive(organization) && organization.sync.status !== 'error';
  useEffect(() => {
    if (!checked) return;
    let current = true;
    Promise.resolve()
      .then(() => fetchOus(orgId))
      .then((tree) => {
        if (current && Array.isArray(tree)) setOus(tree);
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [checked, orgId, organization && organization.sync.syncId]); // eslint-disable-line react-hooks/exhaustive-deps

  const detailsStep = {
    title: 'Organization',
    description: 'Name the organization and say where Multi-Account Quota Agent reads it from.',
    content: <OrganizationDetailsFields orgId={orgId} form={form} setForm={setForm} errors={errors} />,
  };

  const scopeStep = {
    title: 'Scope and defaults',
    description: 'Choose which accounts to import and what they get by default.',
    content: (
      <SpaceBetween size="l">
        {Boolean(submitError) && (
          <AnnouncedAlert type="error" header="The organization could not be registered" statusIconAriaLabel="Error">
            {submitError}
          </AnnouncedAlert>
        )}
        <OrganizationScopeFields form={form} setForm={setForm} errors={errors} ous={ous} />
      </SpaceBetween>
    ),
  };

  const onboarding = registration ? registration.onboarding : null;
  const deployStep = {
    title: 'Deploy the roles',
    description: 'Create the read-only roles in the organization. Nothing is imported yet.',
    content: registration && (
      <SpaceBetween size="l">
        <Alert type="info" header="Check trusted access before you deploy" statusIconAriaLabel="Info">
          The deploy command creates a StackSet, which needs trusted access between CloudFormation StackSets and AWS Organizations. In the management account, run
          aws cloudformation describe-organizations-access. The status must be ENABLED. If it is DISABLED, run aws cloudformation activate-organizations-access,
          which also creates a service-linked role. Do not rely on the list of trusted services of AWS Organizations for this check: it can list the service principal
          of a StackSets delegated administrator as enabled while CloudFormation still reports DISABLED.
        </Alert>
        <Alert type="warning" header="Copy the external ID now" statusIconAriaLabel="Warning">
          The external ID is shown once. It is shared by every account of the organization and is not a secret, but the roles you deploy need exactly this
          value.
        </Alert>
        <SpaceBetween size="xxs">
          <Box variant="awsui-key-label">External ID</Box>
          {registration.externalId ? (
            <CopyToClipboard
              variant="inline"
              textToCopy={registration.externalId}
              copyButtonText={registration.externalId}
              copyButtonAriaLabel="Copy external ID"
              copySuccessText="External ID copied"
              copyErrorText="External ID failed to copy"
            />
          ) : (
            <Box color="text-body-secondary">It was shown when the organization was registered. Open Lost the ID? to read it back.</Box>
          )}
        </SpaceBetween>
        {onboarding && onboarding.deployCommand ? (
          <Command title="Deploy command" code={onboarding.deployCommand} copyText="Copy command" />
        ) : (
          <Alert type="error" statusIconAriaLabel="Error">
            The API did not return a deploy command. Deploy spoke/multi-account-quota-agent-org-onboarding.template.yaml in the management account with the external ID above.
          </Alert>
        )}
        {Boolean(onboarding && onboarding.readerOnlyCommand) && <Command title="Reader role only" code={onboarding.readerOnlyCommand} copyText="Copy reader-only command" />}
        {Boolean(onboarding && onboarding.managementAccountSpokeCommand) && (
          <ExpandableSection headerText="Also read the management account">
            <Command title="Spoke role in the management account" code={onboarding.managementAccountSpokeCommand} copyText="Copy management account command" />
          </ExpandableSection>
        )}
        {Boolean(onboarding && onboarding.templateUrl) && <Box color="text-body-secondary">{`Template: ${onboarding.templateUrl}`}</Box>}
        <ExpandableSection headerText="Lost the ID?">
          <SpaceBetween size="xs">
            <Box>
              The external ID is stored encrypted in Systems Manager Parameter Store in the account where Multi-Account Quota Agent runs. Read it back there with this command;
              use the stack output ExternalIdParameterPrefix for the prefix.
            </Box>
            <CodeBlock code={lostIdCommand(orgId)} language="sh" />
          </SpaceBetween>
        </ExpandableSection>
        <SpaceBetween size="xs">
          <Button onClick={verify} loading={verifying} loadingText="Verifying" iconName="status-positive">
            Verify
          </Button>
          <VerifyResult result={verifyResult} />
        </SpaceBetween>
      </SpaceBetween>
    ),
  };

  const importStep = {
    title: 'Import accounts',
    description: 'Count the accounts first, then import them.',
    content: organization && <ImportPanel organization={organization} sync={sync} />,
  };

  return (
    <Container header={<Header variant="h2">Add organization</Header>}>
      <Wizard
        steps={[detailsStep, scopeStep, deployStep, importStep]}
        activeStepIndex={step}
        onNavigate={handleNavigate}
        onCancel={onClose}
        onSubmit={onClose}
        isLoadingNextStep={registering}
        allowSkipTo={false}
        i18nStrings={wizardStrings(step === 1 ? 'Register organization' : 'Next')}
        submitButtonText="Done"
      />
    </Container>
  );
}

function ImportPanel({ organization, sync }) {
  const state = syncState(organization);
  const { counts } = organization;
  const dryRunDone = !organization.sync.importConfirmed && (state === 'not_imported' || state === 'ok' || state === 'partial');
  const imported = organization.sync.importConfirmed && (state === 'ok' || state === 'partial');
  const toImport = importCount(organization);

  return (
    <SpaceBetween size="l">
      {Boolean(sync.error) && (
        <Alert
          type={sync.pollFailed ? 'warning' : 'error'}
          header={sync.pollFailed ? 'The progress of the sync could not be read' : undefined}
          statusIconAriaLabel={sync.pollFailed ? 'Warning' : 'Error'}
          action={sync.pollFailed ? <Button onClick={sync.retryPolling}>Retry</Button> : undefined}
        >
          {sync.error}
        </Alert>
      )}
      {Boolean(sync.notice) && (
        <Alert type="info" statusIconAriaLabel="Info">
          {sync.notice}
        </Alert>
      )}
      {(state === 'error' || state === 'interrupted') && (
        <Alert type="error" header={state === 'error' ? 'The sync failed' : 'The sync was interrupted'} statusIconAriaLabel="Error">
          {organization.sync.error || 'Choose Check accounts to run it again.'}
        </Alert>
      )}
      {(isSyncActive(organization) || sync.timedOut) && <SyncProgress organization={organization} timedOut={sync.timedOut} />}

      {!isSyncActive(organization) && !imported && (
        <SpaceBetween size="xs">
          <Button onClick={() => sync.start({ import: false })} loading={sync.starting} loadingText="Starting" iconName="search">
            Check accounts
          </Button>
          {!dryRunDone && <Box color="text-body-secondary">The check reads the organization and counts the accounts. It creates nothing.</Box>}
        </SpaceBetween>
      )}

      {dryRunDone && !isSyncActive(organization) && (
        <SpaceBetween size="l">
          <Alert type="info" header="Accounts found" statusIconAriaLabel="Info">
            {dryRunSummary(organization)}
          </Alert>
          <Box>Choose Previous to change the scope with the organizational units now available.</Box>
          <SpaceBetween size="xs">
            <Box>
              Wait until the number below equals the number of accounts (add --call-as DELEGATED_ADMIN in a delegated administrator account), then choose
              Import. A manual sync ignores the back-off of members that failed before.
            </Box>
            <CodeBlock code={STACK_INSTANCES_COMMAND} language="sh" />
          </SpaceBetween>
          <Button variant="primary" disabled={toImport === 0} loading={sync.starting} loadingText="Starting" onClick={() => sync.start({ import: true })}>
            {`Import ${formatNumber(toImport)} ${plural(toImport, 'account')}`}
          </Button>
        </SpaceBetween>
      )}

      {imported && (
        <Alert type="success" header="Import finished" statusIconAriaLabel="Success">
          {`Imported ${formatNumber(counts.imported)} ${plural(counts.imported, 'account')}. ${formatNumber(counts.pendingRole)} ${plural(counts.pendingRole, 'is', 'are')} waiting for the role (status Pending role).`}
        </Alert>
      )}
    </SpaceBetween>
  );
}
