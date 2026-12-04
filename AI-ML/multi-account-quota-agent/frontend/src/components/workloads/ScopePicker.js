// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The accounts of a workload as selector strings: all accessible accounts ('*'), or a chosen list of account ids, organizations
// (o-...) and organizational units (o-.../ou-...). The list is never the full account list: up to 100 accounts matching the
// filter text come from GET /accounts?q=, organizations and OUs from the account summary and, for approvers, the OU tree.
import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import FormField from '@cloudscape-design/components/form-field';
import Multiselect from '@cloudscape-design/components/multiselect';
import RadioGroup from '@cloudscape-design/components/radio-group';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { fetchAccountSummary, fetchAccountsPage, fetchOus } from '../../lib/endpoints';
import { accountLabel } from '../../lib/accounts';
import { isAccountSelector } from '../../lib/workloads';

export const ACCOUNTS_HELPER = 'Account ids, an organization, or all accessible accounts.';
export const ALL_SELECTORS = Object.freeze(['*']);
const FILTER_DELAY_MS = 300;
const ACCOUNT_LIMIT = 100;
const FIELD_I18N = { errorIconAriaLabel: 'Error' };
const I18N = { tokenLimitShowFewer: 'Show fewer entries', tokenLimitShowMore: 'Show more entries' };

export const isAllScope = (value) => value.length === 1 && value[0] === '*';

// The summary of GET /accounts/summary names an organization's fields in the API's snake case or, once normalized, in camel case.
const orgIdOf = (org) => (org && (org.orgId || org.org_id)) || '';
const ouIdOf = (ou) => (ou && (ou.ouId || ou.ou_id)) || '';
const list = (value) => (Array.isArray(value) ? value : []);

const matches = (text, ...fields) => {
  const needle = text.trim().toLowerCase();
  return !needle || fields.some((field) => String(field || '').toLowerCase().includes(needle));
};

const ScopePicker = forwardRef(function ScopePicker({ value, onChange, error, approver = true }, ref) {
  const [mode, setMode] = useState(() => (value.length === 0 || isAllScope(value) ? 'all' : 'some'));
  const [chosen, setChosen] = useState(() => (isAllScope(value) ? [] : value));
  const [filter, setFilter] = useState('');
  const [retries, setRetries] = useState(0);
  const [summary, setSummary] = useState({ organizations: [] });
  const [ous, setOus] = useState({});
  const [found, setFound] = useState({ accounts: [], loading: false, error: '' });
  const labels = useRef(new Map());
  const selectRef = useRef(null);
  const radioRef = useRef(null);
  useImperativeHandle(ref, () => ({ focus: () => (selectRef.current ? selectRef.current.focus() : radioRef.current && radioRef.current.focus()) }));

  // Organizations and their OUs, once.
  useEffect(() => {
    let active = true;
    fetchAccountSummary().then(
      (result) => {
        if (!active) return;
        setSummary({ organizations: list(result && result.organizations) });
        if (!approver) return;
        list(result && result.organizations)
          .map(orgIdOf)
          .filter(Boolean)
          .forEach((orgId) =>
            fetchOus(orgId).then(
              (tree) => active && setOus((previous) => ({ ...previous, [orgId]: tree })),
              () => undefined // the OUs of the summary stay
            )
          );
      },
      () => undefined // accounts can still be chosen by id
    );
    return () => {
      active = false;
    };
  }, [approver]);

  // Accounts matching the filter text, 300 ms after the last keystroke.
  useEffect(() => {
    if (mode !== 'some') return undefined;
    let active = true;
    const timer = setTimeout(() => {
      setFound((previous) => ({ ...previous, loading: true, error: '' }));
      fetchAccountsPage({ q: filter.trim(), limit: ACCOUNT_LIMIT }).then(
        (page) => active && setFound({ accounts: page.accounts, loading: false, error: '' }),
        () => active && setFound({ accounts: [], loading: false, error: 'The accounts could not be loaded.' })
      );
    }, filter ? FILTER_DELAY_MS : 0);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [mode, filter, retries]);

  const groups = useMemo(() => {
    const result = [];
    const remember = (option) => {
      labels.current.set(option.value, option.label);
      return option;
    };
    const accounts = found.accounts.map((account) => remember({ value: account.id, label: accountLabel(account), description: account.id === 'self' ? 'Account this stack runs in' : account.id }));
    if (accounts.length > 0) result.push({ label: 'Accounts', options: accounts });
    const orgs = summary.organizations
      .filter((org) => orgIdOf(org) && matches(filter, orgIdOf(org), org.alias))
      .map((org) => remember({ value: orgIdOf(org), label: org.alias || orgIdOf(org), description: `${orgIdOf(org)}, ${org.accounts ?? 0} accounts` }));
    if (orgs.length > 0) result.push({ label: 'Organizations', options: orgs });
    const units = [];
    summary.organizations.forEach((org) => {
      const orgId = orgIdOf(org);
      const tree = ous[orgId] && ous[orgId].length > 0 ? ous[orgId].map((ou) => ({ id: ou.ouId, name: ou.name, accounts: ou.accounts })) : list(org.ous).map((ou) => ({ id: ouIdOf(ou), name: ou.name, accounts: ou.accounts }));
      tree
        .filter((ou) => ou.id && matches(filter, ou.id, ou.name, orgId))
        .forEach((ou) => units.push(remember({ value: `${orgId}/${ou.id}`, label: ou.name || ou.id, description: `${org.alias || orgId}, ${ou.accounts ?? 0} accounts` })));
    });
    if (units.length > 0) result.push({ label: 'Organizational units', options: units });
    // A complete selector typed into the filter can be used as it is.
    const typed = filter.trim().toLowerCase();
    const offered = result.some((group) => group.options.some((option) => option.value === typed));
    if (typed && isAccountSelector(typed) && !offered && !chosen.includes(typed)) {
      result.push({ label: 'Use what you typed', options: [remember({ value: typed, label: typed, description: 'Add this entry' })] });
    }
    return result;
  }, [found.accounts, summary, ous, filter, chosen]);

  // Tokens keep the name an option had when it was chosen, although the filter has since changed the options.
  const selectedOptions = chosen.map((entry) => ({ value: entry, label: labels.current.get(entry) || (entry === 'self' ? 'This account' : entry) }));

  const chooseMode = (next) => {
    setMode(next);
    onChange(next === 'all' ? [...ALL_SELECTORS] : chosen);
  };
  const choose = (selected) => {
    const next = selected.map((option) => option.value);
    setChosen(next);
    onChange(next);
  };

  return (
    <FormField label="Accounts" description={ACCOUNTS_HELPER} errorText={error} i18nStrings={FIELD_I18N}>
      <SpaceBetween size="s">
        <RadioGroup
          ref={radioRef}
          value={mode}
          onChange={({ detail }) => chooseMode(detail.value)}
          items={[
            { value: 'all', label: 'All accounts I can scan', description: 'Every account you can use, including accounts added later.' },
            { value: 'some', label: 'Selected accounts and organizations', description: 'Account ids, organizations and organizational units.' },
          ]}
          ariaLabel="Which accounts the workload covers"
        />
        {mode === 'some' && (
          <Multiselect
            ref={selectRef}
            options={groups}
            selectedOptions={selectedOptions}
            onChange={({ detail }) => choose(detail.selectedOptions)}
            onLoadItems={({ detail }) => {
              setFilter(detail.filteringText || '');
              // Choosing Retry in the list repeats the same search: the text is unchanged, so only a new attempt starts the request.
              if (detail.samePage) setRetries((count) => count + 1);
            }}
            filteringType="manual"
            filteringPlaceholder="Search by name, account ID or organization ID"
            filteringAriaLabel="Search accounts and organizations"
            statusType={found.loading ? 'loading' : found.error ? 'error' : 'finished'}
            loadingText="Loading accounts"
            errorText={found.error}
            recoveryText="Retry"
            empty="No accounts match"
            placeholder="Choose accounts, organizations or OUs"
            selectedAriaLabel="Selected"
            deselectAriaLabel={(option) => `Remove ${option.label}`}
            ariaLabel="Accounts, organizations and organizational units"
            tokenLimit={4}
            keepOpen
            i18nStrings={I18N}
          />
        )}
      </SpaceBetween>
    </FormField>
  );
});

export default ScopePicker;
