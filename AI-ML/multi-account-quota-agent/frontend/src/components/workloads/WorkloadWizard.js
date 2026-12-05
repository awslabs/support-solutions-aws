// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Create or edit a workload: four steps (name and alert level, services, accounts and Regions, review). The built-in workload
// "All accounts" has two settings only and gets a single form instead. The server checks everything again; the client checks
// first so that a mistake costs no round trip, and shows the server's field messages when it still refuses.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Checkbox from '@cloudscape-design/components/checkbox';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Form from '@cloudscape-design/components/form';
import FormField from '@cloudscape-design/components/form-field';
import Header from '@cloudscape-design/components/header';
import Input from '@cloudscape-design/components/input';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Wizard from '@cloudscape-design/components/wizard';
import { parseList } from '../../lib/accounts';
import { ApiError, friendlyNetworkMessage } from '../../lib/api';
import { createWorkload, resolveSelectors, updateWorkload } from '../../lib/endpoints';
import { plural } from '../../lib/format';
import { DEFAULT_LIMITS, formValuesFor, validateWorkload, workloadBody } from '../../lib/workloads';
import AnnouncedAlert from '../shared/AnnouncedAlert';
import ScopePicker, { isAllScope } from './ScopePicker';
import ServicePicker from './ServicePicker';

const FIELD_I18N = { errorIconAriaLabel: 'Error' };
const WIZARD_I18N = {
  stepNumberLabel: (stepNumber) => `Step ${stepNumber}`,
  collapsedStepsLabel: (stepNumber, stepsCount) => `Step ${stepNumber} of ${stepsCount}`,
  skipToButtonLabel: (step) => `Skip to ${step.title}`,
  navigationAriaLabel: 'Steps',
  cancelButton: 'Cancel',
  previousButton: 'Previous',
  nextButton: 'Next',
  optional: 'optional',
};
const STEP_TITLES = ['Name and alert level', 'Services', 'Accounts and Regions', 'Review and create'];
// The step on which each API field is edited.
const STEP_OF_FIELD = { name: 0, description: 0, watch_threshold_pct: 0, services: 1, accounts: 2, regions: 2, allowed_groups: 2 };
const FIELD_ORDER = ['name', 'description', 'watch_threshold_pct', 'services', 'accounts', 'regions', 'allowed_groups'];
export const WATCH_HELPER = 'The dashboard lists quotas at or above this percent of their limit. Warning starts at 80 and Critical at 90.';

const fieldsOfStep = (fields, step) => FIELD_ORDER.filter((field) => STEP_OF_FIELD[field] === step && fields[field]);

// Creates or updates; the answer is { workload, warnings }.
async function save({ workload, values, virtual }) {
  const body = workloadBody(values, { virtual });
  return workload ? updateWorkload(workload.workloadId, { ...body, revision: workload.revision }) : createWorkload(body);
}

// What the server's refusal means for the form: field messages, a conflict, or plain text.
function describeRefusal(err) {
  if (!(err instanceof ApiError)) return { text: friendlyNetworkMessage(err) };
  const fields = err.code === 'invalid_workload' && err.details && err.details.fields && typeof err.details.fields === 'object' ? err.details.fields : null;
  if (fields) return { fields, text: '' };
  if (err.code === 'revision_conflict') return { conflict: true, text: 'This workload was changed by someone else after you opened it. Reload to see their version, then make your change again.' };
  if (err.code === 'workload_name_taken') return { fields: { name: 'Another workload has this name.' }, text: '' };
  return { text: err.message };
}

function ConflictAlert({ onReload }) {
  return (
    <AnnouncedAlert type="warning" header="The workload changed" action={<Button onClick={onReload}>Reload</Button>}>
      This workload was changed by someone else after you opened it. Reload to see their version, then make your change again.
    </AnnouncedAlert>
  );
}

/**
 * The two settings of the built-in workload: the watch level and whether the scheduled scan includes it.
 */
export function BuiltInWorkloadForm({ workload, limits = DEFAULT_LIMITS, onCancel, onSaved, onReload }) {
  const [values, setValues] = useState(() => formValuesFor(workload));
  const [attempted, setAttempted] = useState(false);
  const [problem, setProblem] = useState({ text: '', conflict: false, fields: {} });
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const watchRef = useRef(null);
  const check = validateWorkload(values, { limits, virtual: true });
  const errors = { ...(attempted ? check.fields : {}), ...problem.fields };

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    setAttempted(true);
    if (!check.ok) {
      if (watchRef.current) watchRef.current.focus();
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setProblem({ text: '', conflict: false, fields: {} });
    try {
      const result = await save({ workload, values, virtual: true });
      onSaved(result);
    } catch (err) {
      setProblem({ conflict: false, fields: {}, ...describeRefusal(err) });
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate>
      <Form
        errorIconAriaLabel="Error"
        header={<Header variant="h2" description="This workload covers the default services in every account you can use. You can change two settings.">{workload.name}</Header>}
        actions={
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" formAction="none" onClick={onCancel}>
              Cancel
            </Button>
            <Button variant="primary" loading={busy} loadingText="Saving">
              Save changes
            </Button>
          </SpaceBetween>
        }
      >
        <SpaceBetween size="l">
          {problem.conflict && <ConflictAlert onReload={onReload} />}
          {Boolean(problem.text) && !problem.conflict && <AnnouncedAlert type="error">{problem.text}</AnnouncedAlert>}
          <FormField label="Watch level (percent)" description={WATCH_HELPER} errorText={errors.watch_threshold_pct} i18nStrings={FIELD_I18N}>
            <Input
              ref={watchRef}
              type="number"
              inputMode="numeric"
              value={values.watchThresholdPct}
              onChange={({ detail }) => setValues({ ...values, watchThresholdPct: detail.value })}
              nativeInputAttributes={{ min: limits.watchMin, max: limits.watchMax }}
            />
          </FormField>
          <Checkbox checked={values.scanEnabled} onChange={({ detail }) => setValues({ ...values, scanEnabled: detail.checked })}>
            Include this workload in the scheduled scan
          </Checkbox>
        </SpaceBetween>
      </Form>
    </form>
  );
}

function Fact({ label, children }) {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      <Box>{children}</Box>
    </div>
  );
}

// The server answers POST /accounts/resolve with 404 when ANY selector of the request matches no account the caller may use, and
// accepts at most 25 selectors. A workload may hold selectors that match nothing yet (they follow accounts that appear later), so
// a 404 is not "0 accounts": the selectors are asked one by one, the ones with no match are left out, and the rest are counted
// together (so an account named twice counts once). More than 25 entries cannot be counted in one request: null.
export const RESOLVE_SELECTOR_LIMIT = 25;
const refusedAsEmpty = (err) => err instanceof ApiError && err.status === 404;

export async function countMatchingAccounts(selectors, resolve = resolveSelectors) {
  if (selectors.length === 0) return 0;
  if (selectors.length > RESOLVE_SELECTOR_LIMIT) return null;
  try {
    return (await resolve(selectors, 1)).matched;
  } catch (err) {
    if (!refusedAsEmpty(err)) throw err;
    // One selector that matches nothing is the whole answer.
    if (selectors.length === 1) return 0;
  }
  const matching = [];
  for (const selector of selectors) {
    try {
      // eslint-disable-next-line no-await-in-loop
      await resolve([selector], 1);
      matching.push(selector);
    } catch (err) {
      if (!refusedAsEmpty(err)) throw err;
    }
  }
  if (matching.length === 0) return 0;
  return (await resolve(matching, 1)).matched;
}

// "This scope matches {n} accounts you can use", asked of the server (a count only; no account is listed).
function ScopeMatches({ selectors }) {
  const [state, setState] = useState({ phase: 'loading', matched: 0 });
  const key = selectors.join('|');
  useEffect(() => {
    let active = true;
    setState({ phase: 'loading', matched: 0 });
    countMatchingAccounts(selectors).then(
      (matched) => active && setState(matched === null ? { phase: 'unknown', matched: 0 } : { phase: 'ok', matched }),
      () => active && setState({ phase: 'unknown', matched: 0 })
    );
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  if (state.phase === 'loading') return <span>Checking the accounts</span>;
  if (state.phase === 'unknown') return <span>The number of matching accounts could not be checked.</span>;
  return <span>{`This scope matches ${state.matched} ${plural(state.matched, 'account')} you can use`}</span>;
}

/**
 * @param {object|null} workload The workload being edited, or null to create one.
 * @param {object} limits The limits of GET /workloads.
 * @param {string[]} otherNames Names of the other custom workloads, for the uniqueness check.
 * @param {Function} onSaved Called with { workload, warnings } after a successful save.
 * @param {Function} onReload Called when the user chooses Reload after a revision conflict.
 */
export default function WorkloadWizard({ workload = null, limits = DEFAULT_LIMITS, otherNames = [], approver = true, onCancel, onSaved, onReload }) {
  const [step, setStep] = useState(0);
  const [values, setValues] = useState(() => formValuesFor(workload));
  const [regionsText, setRegionsText] = useState(() => (workload ? workload.regions.join(', ') : ''));
  const [groupsText, setGroupsText] = useState(() => (workload ? workload.allowedGroups.join(', ') : ''));
  const [shown, setShown] = useState(() => new Set()); // steps whose client-side errors are visible
  const [serverFields, setServerFields] = useState({});
  const [problem, setProblem] = useState({ text: '', conflict: false });
  const [busy, setBusy] = useState(false);
  const [focusRequest, setFocusRequest] = useState(null);
  const inFlight = useRef(false);
  const refs = { name: useRef(null), description: useRef(null), watch_threshold_pct: useRef(null), services: useRef(null), accounts: useRef(null), regions: useRef(null), allowed_groups: useRef(null) };

  const check = useMemo(() => validateWorkload(values, { limits, otherNames }), [values, limits, otherNames]);
  const errorsFor = (field) => serverFields[field] || (shown.has(STEP_OF_FIELD[field]) ? check.fields[field] : undefined);
  const edit = (patch, ...fields) => {
    setValues((previous) => ({ ...previous, ...patch }));
    if (fields.some((field) => serverFields[field])) setServerFields((previous) => Object.fromEntries(Object.entries(previous).filter(([key]) => !fields.includes(key))));
    setProblem({ text: '', conflict: false });
  };

  // Focus the first invalid field once the errors are on screen.
  useEffect(() => {
    if (!focusRequest) return;
    const target = refs[focusRequest.field] && refs[focusRequest.field].current;
    if (target && typeof target.focus === 'function') target.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusRequest]);

  const requestFocus = useCallback((field) => setFocusRequest({ field, n: Date.now() }), []);

  const showStep = (index) => setShown((previous) => new Set([...previous, index]));

  const handleNavigate = ({ detail }) => {
    const target = detail.requestedStepIndex;
    if (target > step) {
      const bad = fieldsOfStep(check.fields, step);
      if (bad.length > 0) {
        showStep(step);
        requestFocus(bad[0]);
        return;
      }
    }
    setStep(target);
  };

  const handleSubmit = async () => {
    if (inFlight.current) return;
    if (!check.ok) {
      const first = FIELD_ORDER.find((field) => check.fields[field]);
      setShown(new Set([0, 1, 2]));
      setStep(STEP_OF_FIELD[first]);
      requestFocus(first);
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setProblem({ text: '', conflict: false });
    try {
      const result = await save({ workload, values, virtual: false });
      onSaved(result);
    } catch (err) {
      const refusal = describeRefusal(err);
      if (refusal.fields) {
        setServerFields(refusal.fields);
        const first = FIELD_ORDER.find((field) => refusal.fields[field]) || Object.keys(refusal.fields)[0];
        if (first in STEP_OF_FIELD) {
          setStep(STEP_OF_FIELD[first]);
          requestFocus(first);
        }
      }
      setProblem({ text: refusal.text || '', conflict: Boolean(refusal.conflict) });
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  // A list with keys, not a fragment: SpaceBetween flattens fragments in React 18 but not from React 19 on, so this keeps the spacing after an upgrade.
  const banner = [
    problem.conflict && <ConflictAlert key="conflict" onReload={onReload} />,
    Boolean(problem.text) && !problem.conflict && (
      <AnnouncedAlert key="problem" type="error">
        {problem.text}
      </AnnouncedAlert>
    ),
  ].filter(Boolean);

  const nameStep = {
    title: STEP_TITLES[0],
    content: (
      <Container header={<Header variant="h2">{STEP_TITLES[0]}</Header>}>
        <SpaceBetween size="l">
          {banner}
          <FormField label="Name" description="Shown in the list and on the dashboard." constraintText="Up to 64 characters." errorText={errorsFor('name')} i18nStrings={FIELD_I18N}>
            <Input ref={refs.name} value={values.name} onChange={({ detail }) => edit({ name: detail.value }, 'name')} placeholder="for example Checkout production" ariaRequired />
          </FormField>
          <FormField label="Description" description="Optional. One line, up to 300 characters." errorText={errorsFor('description')} i18nStrings={FIELD_I18N}>
            <Input ref={refs.description} value={values.description} onChange={({ detail }) => edit({ description: detail.value }, 'description')} autoComplete={false} />
          </FormField>
          <FormField label="Watch level (percent)" description={WATCH_HELPER} errorText={errorsFor('watch_threshold_pct')} i18nStrings={FIELD_I18N}>
            <Input
              ref={refs.watch_threshold_pct}
              type="number"
              inputMode="numeric"
              value={values.watchThresholdPct}
              onChange={({ detail }) => edit({ watchThresholdPct: detail.value }, 'watch_threshold_pct')}
              nativeInputAttributes={{ min: limits.watchMin, max: limits.watchMax }}
            />
          </FormField>
          <Checkbox checked={values.scanEnabled} onChange={({ detail }) => edit({ scanEnabled: detail.checked })}>
            Include this workload in the scheduled scan
          </Checkbox>
        </SpaceBetween>
      </Container>
    ),
  };

  const servicesStep = {
    title: STEP_TITLES[1],
    content: (
      <Container header={<Header variant="h2">{STEP_TITLES[1]}</Header>}>
        <SpaceBetween size="l">
          {banner}
          <ServicePicker ref={refs.services} value={values.services} onChange={(services) => edit({ services }, 'services')} error={errorsFor('services')} max={limits.maxServices} />
        </SpaceBetween>
      </Container>
    ),
  };

  const scopeStep = {
    title: STEP_TITLES[2],
    content: (
      <Container header={<Header variant="h2">{STEP_TITLES[2]}</Header>}>
        <SpaceBetween size="l">
          {banner}
          <ScopePicker ref={refs.accounts} value={values.accounts} onChange={(accounts) => edit({ accounts }, 'accounts')} error={errorsFor('accounts')} approver={approver} />
          <FormField
            label="Regions"
            description="Region names separated by commas, for example us-east-1, eu-west-1."
            constraintText="Leave empty to scan each account's own Regions."
            errorText={errorsFor('regions')}
            i18nStrings={FIELD_I18N}
          >
            <Input
              ref={refs.regions}
              value={regionsText}
              onChange={({ detail }) => {
                setRegionsText(detail.value);
                edit({ regions: parseList(detail.value) }, 'regions');
              }}
            />
          </FormField>
          <FormField
            label="Groups"
            description="Group names separated by commas. Only people in these groups see the workload."
            constraintText="Leave empty to show it to anyone who can use at least one of its accounts."
            errorText={errorsFor('allowed_groups')}
            i18nStrings={FIELD_I18N}
          >
            <Input
              ref={refs.allowed_groups}
              value={groupsText}
              onChange={({ detail }) => {
                setGroupsText(detail.value);
                edit({ allowedGroups: parseList(detail.value) }, 'allowed_groups');
              }}
            />
          </FormField>
        </SpaceBetween>
      </Container>
    ),
  };

  const reviewStep = {
    title: workload ? 'Review and save' : STEP_TITLES[3],
    content: (
      <Container header={<Header variant="h2">{workload ? 'Review and save' : STEP_TITLES[3]}</Header>}>
        <SpaceBetween size="l">
          {banner}
          <ColumnLayout columns={2} variant="text-grid">
            <Fact label="Name">{values.name.trim() || '-'}</Fact>
            <Fact label="Watch level">{`${values.watchThresholdPct}% and above`}</Fact>
            <Fact label="Description">{values.description.trim() || '-'}</Fact>
            <Fact label="Scheduled scan">{values.scanEnabled ? 'Included' : 'Not included'}</Fact>
            <Fact label="Services">{values.services.join(', ') || '-'}</Fact>
            <Fact label="Regions">{values.regions.length > 0 ? values.regions.join(', ') : "Each account's own Regions"}</Fact>
            <Fact label="Accounts">{isAllScope(values.accounts) ? 'All accounts I can scan' : values.accounts.join(', ') || '-'}</Fact>
            <Fact label="Groups">{values.allowedGroups.length > 0 ? values.allowedGroups.join(', ') : 'Anyone who can use at least one of its accounts'}</Fact>
          </ColumnLayout>
          {check.fields.accounts ? null : (
            <Box color="text-body-secondary">
              <ScopeMatches selectors={values.accounts} />
            </Box>
          )}
        </SpaceBetween>
      </Container>
    ),
  };

  return (
    <Wizard
      steps={[nameStep, servicesStep, scopeStep, reviewStep]}
      activeStepIndex={step}
      onNavigate={handleNavigate}
      onCancel={onCancel}
      onSubmit={handleSubmit}
      isLoadingNextStep={busy}
      allowSkipTo={false}
      i18nStrings={{ ...WIZARD_I18N, submitButton: workload ? 'Save changes' : 'Create workload' }}
      submitButtonText={workload ? 'Save changes' : 'Create workload'}
    />
  );
}
