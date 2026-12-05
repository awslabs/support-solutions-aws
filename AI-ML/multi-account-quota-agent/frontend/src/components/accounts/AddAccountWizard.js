// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Add account wizard: step 1 collects the details and registers the account, step 2 shows the one-time external ID and the
// command that deploys the read-only role in that account, with a Verify button.
import { useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import FormField from '@cloudscape-design/components/form-field';
import Header from '@cloudscape-design/components/header';
import Input from '@cloudscape-design/components/input';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Wizard from '@cloudscape-design/components/wizard';
import { parseList, validateRegistration } from '../../lib/accounts';
import { friendlyNetworkMessage } from '../../lib/api';
import { registerAccount, verifyAccount } from '../../lib/endpoints';
import CodeBlock from '../chat/CodeBlock';
import AnnouncedAlert from '../shared/AnnouncedAlert';

const WIZARD_I18N = {
  stepNumberLabel: (stepNumber) => `Step ${stepNumber}`,
  collapsedStepsLabel: (stepNumber, stepsCount) => `Step ${stepNumber} of ${stepsCount}`,
  skipToButtonLabel: (step) => `Skip to ${step.title}`,
  navigationAriaLabel: 'Steps',
  cancelButton: 'Cancel',
  previousButton: 'Previous',
  nextButton: 'Register account',
  submitButton: 'Done',
  optional: 'optional',
};
const FIELD_I18N = { errorIconAriaLabel: 'Error' };
const EMPTY = { accountId: '', alias: '', regions: '', groups: '' };

function VerifyResult({ result }) {
  if (!result) return null;
  return result.ok ? (
    <Alert type="success" header="The role is reachable" statusIconAriaLabel="Success">
      Multi-Account Quota Agent assumed the role and read Service Quotas in this account.
    </Alert>
  ) : (
    <Alert type="warning" header="The role is not reachable yet" statusIconAriaLabel="Warning">
      {result.message ? `${result.message} ` : ''}Deploy the stack in the account with the command above, then select Verify.
    </Alert>
  );
}

/**
 * @param {string} [initialAccountId] The account ID already entered in the Add dialog.
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 * @param {Function} onClose Called when the wizard is cancelled or finished.
 * @param {Function} onRegistered Called once the account is registered, so the list can refresh.
 * @param {Function} onVerified Called after a Verify, so the list can refresh.
 */
export default function AddAccountWizard({ initialAccountId = '', notify, onClose, onRegistered, onVerified }) {
  const [step, setStep] = useState(0);
  const [form, setForm] = useState({ ...EMPTY, accountId: initialAccountId });
  const [errors, setErrors] = useState({});
  const [registering, setRegistering] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [registration, setRegistration] = useState(null);
  const [verifying, setVerifying] = useState(false);
  const [verifyResult, setVerifyResult] = useState(null);
  const registered = registration !== null;
  // The API answers an account that existed before with no external ID and no command: they were shown when it was first registered.
  const alreadyRegistered = registered && registration.created === false && !registration.externalId && !registration.deployCommand;

  const update = (field) => ({ detail }) => setForm((previous) => ({ ...previous, [field]: detail.value }));

  const register = async () => {
    const found = validateRegistration(form);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setRegistering(true);
    setSubmitError('');
    try {
      const accountId = form.accountId.trim();
      const result = await registerAccount(accountId, {
        alias: form.alias.trim(),
        regions: parseList(form.regions),
        allowedGroups: parseList(form.groups),
      });
      setRegistration({ ...result, accountId });
      setVerifyResult(result.verify);
      setStep(1);
      if (result.created === false) {
        notify({ type: 'warning', content: `${form.alias.trim()} was already registered. Its name, Regions and groups were replaced with what you entered.` });
      } else {
        notify({ type: 'success', content: `${form.alias.trim()} was registered. Deploy the role to finish.` });
      }
      await onRegistered();
    } catch (err) {
      setSubmitError(friendlyNetworkMessage(err));
    } finally {
      setRegistering(false);
    }
  };

  const verify = async () => {
    setVerifying(true);
    try {
      const result = await verifyAccount(registration.accountId);
      setVerifyResult(result);
      await onVerified();
    } catch (err) {
      setVerifyResult({ ok: false, message: friendlyNetworkMessage(err) });
    } finally {
      setVerifying(false);
    }
  };

  const handleNavigate = ({ detail }) => {
    if (detail.reason === 'next' && step === 0 && !registered) {
      register();
      return;
    }
    setStep(detail.requestedStepIndex);
  };

  const detailsStep = {
    title: 'Account details',
    description: 'Name the account and choose who can use it.',
    content: (
      <SpaceBetween size="l">
        {registered && <Alert type="info">This account is registered. Its details cannot be changed here; remove it and add it again to change them.</Alert>}
        {Boolean(submitError) && (
          <AnnouncedAlert type="error" header="The account could not be registered" statusIconAriaLabel="Error">
            {submitError}
          </AnnouncedAlert>
        )}
        <FormField label="Account ID" description="The 12-digit ID of the account to connect." errorText={errors.accountId} i18nStrings={FIELD_I18N}>
          <Input value={form.accountId} onChange={update('accountId')} inputMode="numeric" disabled={registered} autoComplete={false} ariaRequired />
        </FormField>
        <FormField label="Alias" description="A name people will recognize, for example Production." errorText={errors.alias} i18nStrings={FIELD_I18N}>
          <Input value={form.alias} onChange={update('alias')} disabled={registered} autoComplete={false} ariaRequired />
        </FormField>
        <FormField
          label="Regions"
          description="Regions to read, separated by commas."
          constraintText="Leave empty to use this deployment's Region."
          errorText={errors.regions}
          i18nStrings={FIELD_I18N}
        >
          <Input value={form.regions} onChange={update('regions')} placeholder="us-east-1, eu-west-1" disabled={registered} autoComplete={false} />
        </FormField>
        <FormField
          label="Allowed groups"
          description="Cognito groups whose members may use this account, separated by commas."
          constraintText="Members of quota-approvers can always use every registered account."
          i18nStrings={FIELD_I18N}
        >
          <Input value={form.groups} onChange={update('groups')} placeholder="platform-team" disabled={registered} autoComplete={false} />
        </FormField>
      </SpaceBetween>
    ),
  };

  const deployStep = {
    title: 'Deploy the role',
    description: 'Create the read-only role in the account you are adding.',
    content: registration && (
      <SpaceBetween size="l">
        {alreadyRegistered ? (
          <Alert type="info" header="This account was already registered" statusIconAriaLabel="Info">
            Its details were updated. The external ID of a registered account is not shown again, and no new deploy command is created. Choose Verify to check
            that Multi-Account Quota Agent can still assume the role in the account.
          </Alert>
        ) : (
          <SpaceBetween size="l">
            <Alert type="warning" header="Copy the external ID now" statusIconAriaLabel="Warning">
              The external ID is shown once. It is stored encrypted in Systems Manager Parameter Store and cannot be displayed again.
            </Alert>
            <SpaceBetween size="xxs">
              <Box variant="awsui-key-label">External ID</Box>
              <CopyToClipboard
                variant="inline"
                textToCopy={registration.externalId}
                copyButtonText={registration.externalId || 'Not returned'}
                copyButtonAriaLabel="Copy external ID"
                copySuccessText="External ID copied"
                copyErrorText="External ID failed to copy"
                disabled={!registration.externalId}
              />
            </SpaceBetween>
            <SpaceBetween size="xs">
              <Box variant="awsui-key-label">Deploy command</Box>
              {registration.deployCommand ? (
                <SpaceBetween size="xs">
                  <CodeBlock code={registration.deployCommand} language="sh" />
                  <CopyToClipboard
                    variant="button"
                    textToCopy={registration.deployCommand}
                    copyButtonText="Copy command"
                    copySuccessText="Command copied"
                    copyErrorText="Command failed to copy"
                  />
                </SpaceBetween>
              ) : (
                <Alert type="error" statusIconAriaLabel="Error">
                  The API did not return a deploy command. Deploy spoke/multi-account-quota-agent-spoke.template.yaml in the account with the external ID above.
                </Alert>
              )}
              {Boolean(registration.templateUrl) && <Box color="text-body-secondary">{`Template: ${registration.templateUrl}`}</Box>}
            </SpaceBetween>
          </SpaceBetween>
        )}
        <SpaceBetween size="xs">
          <Button onClick={verify} loading={verifying} loadingText="Verifying" iconName="status-positive">
            Verify
          </Button>
          <VerifyResult result={verifyResult} />
        </SpaceBetween>
      </SpaceBetween>
    ),
  };

  return (
    <Container header={<Header variant="h2">Add account</Header>}>
      <Wizard
        steps={[detailsStep, deployStep]}
        activeStepIndex={step}
        onNavigate={handleNavigate}
        onCancel={onClose}
        onSubmit={onClose}
        isLoadingNextStep={registering}
        allowSkipTo={false}
        i18nStrings={WIZARD_I18N}
        submitButtonText="Done"
      />
    </Container>
  );
}
