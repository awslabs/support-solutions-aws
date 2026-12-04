// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The form fields of an organization, shared by the Add organization wizard (which splits them over two steps) and the Edit form.
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Checkbox from '@cloudscape-design/components/checkbox';
import FormField from '@cloudscape-design/components/form-field';
import Input from '@cloudscape-design/components/input';
import Multiselect from '@cloudscape-design/components/multiselect';
import RadioGroup from '@cloudscape-design/components/radio-group';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { parseList } from '../../lib/accounts';

export const FIELD_I18N = { errorIconAriaLabel: 'Error' };

const setter = (setForm, field) => ({ detail }) => setForm((previous) => ({ ...previous, [field]: detail.value }));

// Chooses organizational units from the tree that a dry run read, and writes the ids into the same text field as typing does.
function OuPicker({ ous, value, onChange, label, disabled }) {
  if (!ous || ous.length === 0) return null;
  const chosen = new Set(parseList(value));
  const options = ous.map((ou) => ({ value: ou.ouId, label: ou.name, description: `${ou.ouId}, ${ou.accounts} ${ou.accounts === 1 ? 'account' : 'accounts'}` }));
  return (
    <Multiselect
      options={options}
      selectedOptions={options.filter((option) => chosen.has(option.value))}
      onChange={({ detail }) => {
        const picked = detail.selectedOptions.map((option) => option.value);
        const typed = parseList(value).filter((id) => !options.some((option) => option.value === id));
        onChange({ detail: { value: [...typed, ...picked].join(', ') } });
      }}
      filteringType="auto"
      placeholder="Choose from the organization"
      filteringPlaceholder="Search organizational units"
      filteringAriaLabel={`Search ${label}`}
      selectedAriaLabel="Selected"
      deselectAriaLabel={(option) => `Remove ${option.label}`}
      ariaLabel={label}
      tokenLimit={3}
      disabled={disabled}
      expandToViewport
    />
  );
}

/**
 * Step 1: the name, and where the organization is read from.
 * @param {string} orgId The organization id (read-only here; it was entered in the Add dialog).
 */
export function OrganizationDetailsFields({ orgId, form, setForm, errors, disabled = false, showDelegationWarning = true }) {
  return (
    <SpaceBetween size="l">
      <FormField label="Organization ID" description="The organization to connect.">
        <Box variant="code">{orgId}</Box>
      </FormField>
      <FormField label="Name" description="A name people will recognize, for example Acme." errorText={errors.alias} i18nStrings={FIELD_I18N}>
        <Input value={form.alias} onChange={setter(setForm, 'alias')} disabled={disabled} autoComplete={false} ariaRequired />
      </FormField>
      <FormField
        label="Where the organization is read"
        description="Multi-Account Quota Agent lists the accounts of the organization from the management account or from a delegated administrator for CloudFormation StackSets."
        i18nStrings={FIELD_I18N}
      >
        <SpaceBetween size="s">
          <RadioGroup
            value={form.discovery}
            onChange={({ detail }) => setForm((previous) => ({ ...previous, discovery: detail.value }))}
            items={[
              { value: 'self', label: 'In this account (it is the management account or a delegated administrator)' },
              { value: 'other', label: 'In another account' },
            ]}
            ariaLabel="Where the organization is read"
          />
          {form.discovery === 'other' && (
            <SpaceBetween size="s">
              <FormField
                label="Account ID"
                description="The account that holds the organization reader role."
                errorText={errors.discoveryAccountId}
                i18nStrings={FIELD_I18N}
              >
                <Input
                  value={form.discoveryAccountId}
                  onChange={setter(setForm, 'discoveryAccountId')}
                  inputMode="numeric"
                  disabled={disabled}
                  autoComplete={false}
                  ariaRequired
                />
              </FormField>
              <FormField
                label="Type of this account"
                description="Optional. It sets the DeployedIn value in the deploy commands until Multi-Account Quota Agent can read the organization. If you leave it empty, the commands can contain a placeholder that you replace."
                i18nStrings={FIELD_I18N}
              >
                <RadioGroup
                  value={form.discoveryKind || null}
                  onChange={({ detail }) => setForm((previous) => ({ ...previous, discoveryKind: detail.value }))}
                  items={[
                    { value: 'management', label: 'The management account', disabled },
                    { value: 'delegated_admin', label: 'A delegated administrator for CloudFormation StackSets', disabled },
                  ]}
                  ariaLabel="Type of the account that holds the organization reader role"
                />
              </FormField>
            </SpaceBetween>
          )}
        </SpaceBetween>
      </FormField>
      {showDelegationWarning && (
        <Alert type="warning" header="A delegated administrator for StackSets has broad rights" statusIconAriaLabel="Warning">
          An account that is a delegated administrator for CloudFormation StackSets can deploy stacks to every account of the organization. Use the
          management account, or a delegated administrator that you trust with that access.
        </Alert>
      )}
    </SpaceBetween>
  );
}

/**
 * Step 2: which accounts are imported and what they get by default.
 * @param {object[]} [ous] The organizational units read by a dry run, offered as a list to choose from.
 */
export function OrganizationScopeFields({ form, setForm, errors, ous = [], disabled = false }) {
  return (
    <SpaceBetween size="l">
      <FormField
        label="Accounts to import"
        description="Nothing is imported until you start the import in the last step."
        errorText={errors.includeOus}
        i18nStrings={FIELD_I18N}
      >
        <SpaceBetween size="s">
          <RadioGroup
            value={form.scope}
            onChange={({ detail }) => setForm((previous) => ({ ...previous, scope: detail.value }))}
            items={[
              { value: 'all', label: 'The whole organization' },
              { value: 'ous', label: 'Selected organizational units' },
            ]}
            ariaLabel="Accounts to import"
          />
          {form.scope === 'ous' && (
            <SpaceBetween size="xs">
              <Input
                value={form.includeOus}
                onChange={setter(setForm, 'includeOus')}
                placeholder="ou-ab12-11111111, ou-ab12-22222222"
                ariaLabel="Organizational unit IDs to include"
                disabled={disabled}
                autoComplete={false}
              />
              <OuPicker ous={ous} value={form.includeOus} onChange={setter(setForm, 'includeOus')} label="Organizational units to include" disabled={disabled} />
            </SpaceBetween>
          )}
        </SpaceBetween>
      </FormField>
      <FormField
        label="Organizational units to exclude"
        description="Optional. Accounts under these units, at any depth, are not imported."
        constraintText="Target the same OUs you include: excluding an OU here only skips the import, and a StackSet that targets the root still creates the role in it."
        errorText={errors.excludeOus}
        i18nStrings={FIELD_I18N}
      >
        <SpaceBetween size="xs">
          <Input
            value={form.excludeOus}
            onChange={setter(setForm, 'excludeOus')}
            ariaLabel="Organizational unit IDs to exclude"
            disabled={disabled}
            autoComplete={false}
          />
          <OuPicker ous={ous} value={form.excludeOus} onChange={setter(setForm, 'excludeOus')} label="Organizational units to exclude" disabled={disabled} />
        </SpaceBetween>
      </FormField>
      <FormField
        label="Accounts to exclude"
        description="Optional. 12-digit account IDs, separated by commas."
        errorText={errors.excludeAccounts}
        i18nStrings={FIELD_I18N}
      >
        <Input value={form.excludeAccounts} onChange={setter(setForm, 'excludeAccounts')} disabled={disabled} autoComplete={false} />
      </FormField>
      <Checkbox
        checked={form.includeManagement}
        onChange={({ detail }) => setForm((previous) => ({ ...previous, includeManagement: detail.checked }))}
        disabled={disabled}
        description="The StackSet does not deploy to the management account, so the role there has to be created with the plain spoke template."
      >
        Include the management account
      </Checkbox>
      <FormField
        label="Default Regions"
        description="Regions to read in every imported account, separated by commas."
        constraintText="Leave empty to use this deployment's Region."
        errorText={errors.regions}
        i18nStrings={FIELD_I18N}
      >
        <Input value={form.regions} onChange={setter(setForm, 'regions')} placeholder="us-east-1, eu-west-1" disabled={disabled} autoComplete={false} />
      </FormField>
      <FormField
        label="Default groups"
        description="Cognito groups whose members may use the imported accounts, separated by commas."
        constraintText="Leave empty to allow approvers only. Members of quota-approvers can always use every registered account."
        errorText={errors.groups}
        i18nStrings={FIELD_I18N}
      >
        <Input value={form.groups} onChange={setter(setForm, 'groups')} placeholder="platform-team" disabled={disabled} autoComplete={false} />
      </FormField>
    </SpaceBetween>
  );
}
