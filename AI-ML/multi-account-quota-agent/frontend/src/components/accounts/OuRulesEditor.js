// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// OU rules: a rule sets the groups, the Regions or both for the accounts under one organizational unit; the deepest matching
// rule wins, and anything a rule leaves empty falls back to the organization default. The editor edits rows of text
// (see rulesToRows and rowsToRules in lib/accounts.js); OuRulesTable shows the stored rules read-only.
import Autosuggest from '@cloudscape-design/components/autosuggest';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import FormField from '@cloudscape-design/components/form-field';
import Header from '@cloudscape-design/components/header';
import Input from '@cloudscape-design/components/input';
import Table from '@cloudscape-design/components/table';
import { MAX_RULES, NO_GROUPS_WORD } from '../../lib/accounts';
import { TableEmptyState } from '../pipeline/ResultsTable';

const FIELD_I18N = { errorIconAriaLabel: 'Error' };

const ouName = (ous, ouId) => {
  const found = (ous || []).find((ou) => ou.ouId === ouId);
  return found ? found.name : ouId;
};

const groupsText = (rule) => (rule.allowedGroups === null ? 'Organization default' : rule.allowedGroups.length === 0 ? 'Approvers only' : rule.allowedGroups.join(', '));
const regionsText = (rule) => (rule.regions === null ? 'Organization default' : rule.regions.join(', '));

/**
 * @param {object[]} rules The stored rules of an organization: { ouId, allowedGroups, regions } (null = not set by the rule).
 * @param {object[]} [ous] The organizational unit tree, for names.
 */
export function OuRulesTable({ rules, ous }) {
  return (
    <Table
      variant="embedded"
      items={rules}
      trackBy="ouId"
      wrapLines
      ariaLabels={{ tableLabel: 'OU rules' }}
      header={
        <Header variant="h3" counter={`(${rules.length})`} description="Settings for the accounts under an organizational unit. The deepest matching rule wins.">
          OU rules
        </Header>
      }
      columnDefinitions={[
        { id: 'ou', header: 'Organizational unit', cell: (rule) => (ouName(ous, rule.ouId) === rule.ouId ? rule.ouId : `${ouName(ous, rule.ouId)} (${rule.ouId})`), isRowHeader: true, minWidth: 200 },
        { id: 'groups', header: 'Groups', cell: groupsText, minWidth: 160 },
        { id: 'regions', header: 'Regions', cell: regionsText, minWidth: 160 },
      ]}
      empty={<TableEmptyState title="No OU rules" body="Every account gets the organization defaults." />}
    />
  );
}

/**
 * @param {object[]} rows Rows of text { ouId, groups, regions }.
 * @param {Function} onChange Called with the new rows.
 * @param {object[]} [errors] One entry per row from validateRules.
 * @param {object[]} [ous] The organizational unit tree ({ ouId, name, path, accounts }) that the OU field suggests from.
 */
export default function OuRulesEditor({ rows, onChange, errors = [], ous = [], disabled = false }) {
  const items = rows.map((row, index) => ({ ...row, index }));
  const set = (index, field) => ({ detail }) => onChange(rows.map((row, at) => (at === index ? { ...row, [field]: detail.value } : row)));
  const options = ous.map((ou) => ({ value: ou.ouId, label: ou.name, description: `${ou.ouId}, ${ou.accounts} ${ou.accounts === 1 ? 'account' : 'accounts'}` }));

  return (
    <Table
      variant="embedded"
      items={items}
      trackBy="index"
      ariaLabels={{ tableLabel: 'OU rules' }}
      header={
        <Header
          variant="h3"
          counter={`(${rows.length})`}
          description="Set the groups, the Regions or both for the accounts under an organizational unit. The deepest matching rule wins."
          actions={
            <Button iconName="add-plus" disabled={disabled || rows.length >= MAX_RULES} onClick={() => onChange([...rows, { ouId: '', groups: '', regions: '' }])}>
              Add rule
            </Button>
          }
        >
          OU rules
        </Header>
      }
      columnDefinitions={[
        {
          id: 'ou',
          header: 'Organizational unit',
          minWidth: 260,
          cell: (row) => (
            <FormField errorText={(errors[row.index] || {}).ouId} i18nStrings={FIELD_I18N} stretch>
              <Autosuggest
                value={row.ouId}
                onChange={set(row.index, 'ouId')}
                options={options}
                enteredTextLabel={(value) => `Use ${value}`}
                ariaLabel={`Organizational unit of rule ${row.index + 1}`}
                placeholder="ou-ab12-11111111"
                disabled={disabled}
              />
            </FormField>
          ),
        },
        {
          id: 'groups',
          header: 'Groups',
          minWidth: 220,
          cell: (row) => (
            <FormField errorText={(errors[row.index] || {}).rule} constraintText={`Empty keeps the default. ${NO_GROUPS_WORD} allows approvers only.`} i18nStrings={FIELD_I18N} stretch>
              <Input value={row.groups} onChange={set(row.index, 'groups')} ariaLabel={`Groups of rule ${row.index + 1}`} placeholder="payments" disabled={disabled} autoComplete={false} />
            </FormField>
          ),
        },
        {
          id: 'regions',
          header: 'Regions',
          minWidth: 220,
          cell: (row) => (
            <FormField errorText={(errors[row.index] || {}).regions} constraintText="Empty keeps the default." i18nStrings={FIELD_I18N} stretch>
              <Input value={row.regions} onChange={set(row.index, 'regions')} ariaLabel={`Regions of rule ${row.index + 1}`} placeholder="eu-west-1" disabled={disabled} autoComplete={false} />
            </FormField>
          ),
        },
        {
          id: 'remove',
          header: <Box variant="span">Remove</Box>,
          minWidth: 90,
          cell: (row) => (
            <Button iconName="remove" variant="icon" disabled={disabled} ariaLabel={`Remove rule ${row.index + 1}`} onClick={() => onChange(rows.filter((_, at) => at !== row.index))} />
          ),
        },
      ]}
      empty={<TableEmptyState title="No OU rules" body="Every account gets the organization defaults. Choose Add rule to set groups or Regions for an organizational unit." />}
    />
  );
}
