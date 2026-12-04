// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pipeline: run the five-step check against your account and read the result.
import { useCallback, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Button from '@cloudscape-design/components/button';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import AccountSelector from '../components/accounts/AccountSelector';
import { useAccountDirectory } from '../components/accounts/AccountDirectory';
import SelectionNotice, { RemovedSelectionNotice } from '../components/accounts/SelectionNotice';
import PipelineResults from '../components/pipeline/PipelineResults';
import PipelineSteps from '../components/pipeline/PipelineSteps';
import RunSettings from '../components/pipeline/RunSettings';
import { interpretResponse, notificationTypeFor } from '../components/pipeline/pipelineHelpers';
import { SELECT_ALL, SELECTION_REFUSED_CODE, USE_ALL_ACCOUNTS_TEXT, isSelectionRefusal, selectionNoteOf, selectionRefusedMessage } from '../lib/accounts';
import { ApiError, apiPost, friendlyNetworkMessage } from '../lib/api';
import { defaultServiceCodes, presetCodes } from '../lib/catalog';
import { DEFAULT_THRESHOLD, DEMO_PRESET, severityLabel } from '../lib/format';
import { useCatalog } from '../lib/useCatalog';

const MAX_HISTORY = 20;

/**
 * @param {object[]} runHistory Newest first. Each entry is a /pipeline response plus ts.
 * @param {Function} setRunHistory State setter owned by App; a completed run is prepended to the history.
 * @param {Function} notify notify({ type: 'success'|'error'|'warning'|'info', content }) shows a Flashbar item.
 */
export default function PipelinePage({ runHistory, setRunHistory, notify }) {
  const { catalog, loading: catalogLoading, error: catalogError } = useCatalog();
  const { accounts, requestAccounts, selectedCount, reportSelection, setSelection } = useAccountDirectory();
  const [threshold, setThreshold] = useState(String(DEFAULT_THRESHOLD));
  // null until the user changes the selection: the catalog's default services are then preselected as soon as they are known.
  const [chosenServices, setChosenServices] = useState(null);
  const services = useMemo(() => chosenServices ?? defaultServiceCodes(catalog), [chosenServices, catalog]);
  const [running, setRunning] = useState(false);
  // Start from the latest recorded run so that leaving this page and coming back does not lose the result.
  const [result, setResult] = useState(() => (Array.isArray(runHistory) && runHistory.length > 0 ? runHistory[0] : null));
  const [runError, setRunError] = useState(null);
  // The code of the refusal, so that an unusable account selection offers its own remedy.
  const [runErrorCode, setRunErrorCode] = useState('');
  // A ref, not state, so a second submit in the same tick cannot start a second request.
  const inFlight = useRef(false);

  const applyDemoPreset = useCallback(() => {
    setThreshold(String(DEMO_PRESET.threshold));
    setChosenServices(presetCodes(catalog, DEMO_PRESET.services));
  }, [catalog]);

  const runPipeline = useCallback(
    async ({ thresholdPct, serviceCodes, accountIds }) => {
      if (inFlight.current) return;
      inFlight.current = true;
      setRunning(true);
      setResult(null);
      setRunError(null);
      setRunErrorCode('');
      reportSelection(null);
      try {
        // This page only recommends: auto_increase is always false.
        const body = { threshold_pct: thresholdPct, services: serviceCodes, auto_increase: false };
        // Selectors: '*' for every accessible account, an organization id, an OU path or account ids. The API expands them.
        if (accountIds.length > 0) body.accounts = accountIds;
        const { status, data, correlationId } = await apiPost('/pipeline', body);
        if (isSelectionRefusal(status, data)) throw new ApiError(selectionRefusedMessage(correlationId), status, correlationId, SELECTION_REFUSED_CODE);
        const outcome = interpretResponse(status, data, correlationId);
        if (outcome.kind === 'error') throw new ApiError(outcome.message, status, correlationId);
        setResult(data);
        // A selection that matches more accounts than a run can use says so (the first accounts are used).
        reportSelection(selectionNoteOf(data));
        if (outcome.kind === 'complete') {
          setRunHistory((history) => [{ ...data, ts: Date.now() }, ...history].slice(0, MAX_HISTORY));
          const severity = data.steps.report.severity;
          notify({
            type: notificationTypeFor(severity),
            content: severity ? `Pipeline run complete. Severity: ${severityLabel(severity)}.` : 'Pipeline run complete.',
          });
        } else {
          // A timeout returns the steps that finished but no report. Show them, and keep the run out of the history.
          notify({ type: 'warning', content: 'The pipeline stopped early. Some steps did not run.' });
        }
      } catch (err) {
        const message = friendlyNetworkMessage(err);
        setRunError(message);
        setRunErrorCode(err instanceof ApiError ? err.code : '');
        notify({ type: 'error', content: message });
      } finally {
        inFlight.current = false;
        setRunning(false);
      }
    },
    [notify, reportSelection, setRunHistory]
  );

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Detect, predict, diagnose, act and report on your accounts. Runs started here only recommend limit increases; they never submit a request."
          actions={<AccountSelector disabled={running} />}
        >
          Pipeline
        </Header>
      }
    >
      <SpaceBetween size="l">
        <RunSettings
          threshold={threshold}
          onThresholdChange={setThreshold}
          services={services}
          onServicesChange={setChosenServices}
          running={running}
          onRun={(run) => runPipeline({ ...run, accountIds: requestAccounts })}
          onUseDemoPreset={applyDemoPreset}
          catalog={catalog}
          catalogLoading={catalogLoading}
          catalogError={catalogError}
          accountCount={selectedCount}
        />
        <RemovedSelectionNotice />
        <SelectionNotice />
        {runError && (
          <Alert
            type="error"
            header="Pipeline run failed"
            dismissible
            onDismiss={() => setRunError(null)}
            dismissAriaLabel="Dismiss"
            statusIconAriaLabel="Error"
            action={
              runErrorCode === SELECTION_REFUSED_CODE ? (
                <Button
                  onClick={() => {
                    setSelection([SELECT_ALL]);
                    setRunError(null);
                    setRunErrorCode('');
                  }}
                >
                  {USE_ALL_ACCOUNTS_TEXT}
                </Button>
              ) : undefined
            }
          >
            {runError}
          </Alert>
        )}
        <PipelineSteps result={result} running={running} />
        {result && !running && <PipelineResults result={result} accounts={accounts} />}
      </SpaceBetween>
    </ContentLayout>
  );
}
