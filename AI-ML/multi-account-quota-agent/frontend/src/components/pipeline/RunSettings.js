// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Run settings: threshold and services inputs with validation, a demo preset and the Run pipeline button.
import { useMemo, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import Form from '@cloudscape-design/components/form';
import FormField from '@cloudscape-design/components/form-field';
import Grid from '@cloudscape-design/components/grid';
import Header from '@cloudscape-design/components/header';
import Input from '@cloudscape-design/components/input';
import Multiselect from '@cloudscape-design/components/multiselect';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { serviceOptionGroups } from '../../lib/catalog';
import { SCAN_SIZE_LIMIT, SCAN_SIZE_WARNING, SERVICES_ERROR, cleanServiceCodes, parseThreshold, scanSize } from './pipelineHelpers';

// Selected tokens show the code alone, without the description, so they stay on one line.
const toToken = (code) => ({ value: code, label: code });

const MULTISELECT_STRINGS = {
  tokenLimitShowFewer: 'Show fewer services',
  tokenLimitShowMore: 'Show more services',
};
const TOKEN_LIMIT = 6;
const FIELD_STRINGS = { errorIconAriaLabel: 'Error' };
const GRID_DEFINITION = [{ colspan: { default: 12, xs: 4 } }, { colspan: { default: 12, xs: 8 } }];
// Lets assistive technology announce the range and keeps the arrow keys inside it. The form still validates the text itself.
const THRESHOLD_ATTRIBUTES = { min: 0, max: 100 };

/**
 * @param {string} threshold Raw text of the threshold input.
 * @param {(value: string) => void} onThresholdChange
 * @param {string[]} services Selected service codes.
 * @param {(codes: string[]) => void} onServicesChange
 * @param {boolean} running A run is in flight. The Run button shows its loading state and ignores clicks.
 * @param {(run: { thresholdPct: number, serviceCodes: string[] }) => void} onRun Called only with valid input.
 * @param {() => void} onUseDemoPreset
 * @param {{ services: object[] }} catalog The service catalog behind the picker.
 * @param {boolean} catalogLoading The catalog request is still running.
 * @param {string} catalogError Why the catalog could not be loaded; the picker then offers a short built-in list.
 * @param {number} accountCount Accounts the run covers, for the size warning.
 */
export default function RunSettings({
  threshold,
  onThresholdChange,
  services,
  onServicesChange,
  running,
  onRun,
  onUseDemoPreset,
  catalog,
  catalogLoading,
  catalogError,
  accountCount,
}) {
  // Errors stay hidden until the first submit, then follow the inputs live.
  const [attempted, setAttempted] = useState(false);
  const thresholdCheck = useMemo(() => parseThreshold(threshold), [threshold]);
  const codes = useMemo(() => cleanServiceCodes(services), [services]);
  const options = useMemo(() => serviceOptionGroups(catalog, codes), [catalog, codes]);
  const selectedOptions = useMemo(() => codes.map(toToken), [codes]);

  const thresholdError = attempted ? thresholdCheck.error : null;
  const servicesError = attempted && codes.length === 0 ? SERVICES_ERROR : null;

  const handleSubmit = (event) => {
    event.preventDefault();
    if (running) return;
    setAttempted(true);
    if (thresholdCheck.error || codes.length === 0) return;
    onRun({ thresholdPct: thresholdCheck.value, serviceCodes: codes });
  };

  return (
    <Container header={<Header variant="h2" description="Choose the services to scan and the utilization level to keep.">Run settings</Header>}>
      {/* Form renders a div, so the native form element supplies submit-on-Enter. Native validation is off; the fields validate themselves. */}
      <form onSubmit={handleSubmit} noValidate>
        <Form
          errorIconAriaLabel="Error"
          actions={
            <Button variant="primary" loading={running} loadingText="Running pipeline">
              Run pipeline
            </Button>
          }
          secondaryActions={
            <Button formAction="none" onClick={onUseDemoPreset}>
              Use demo preset
            </Button>
          }
        >
          <SpaceBetween size="l">
            <Grid gridDefinition={GRID_DEFINITION}>
              <FormField
                label="Threshold (percent)"
                description="Detect keeps quotas at or above this utilization."
                constraintText="Enter a value from 0 to 100."
                errorText={thresholdError}
                i18nStrings={FIELD_STRINGS}
              >
                <Input
                  type="number"
                  inputMode="decimal"
                  step="any"
                  value={threshold}
                  onChange={({ detail }) => onThresholdChange(detail.value)}
                  nativeInputAttributes={THRESHOLD_ATTRIBUTES}
                  ariaRequired
                />
              </FormField>
              <FormField
                label="Services"
                description="Service Quotas service codes to scan, grouped by category."
                constraintText="Choose one or more services."
                errorText={servicesError}
                i18nStrings={FIELD_STRINGS}
              >
                <Multiselect
                  options={options}
                  selectedOptions={selectedOptions}
                  statusType={catalogLoading ? 'loading' : 'finished'}
                  loadingText="Loading services"
                  filteringType="auto"
                  filteringPlaceholder="Find a service"
                  filteringAriaLabel="Find a service"
                  tokenLimit={TOKEN_LIMIT}
                  keepOpen
                  onChange={({ detail }) => onServicesChange(detail.selectedOptions.map((option) => option.value))}
                  placeholder="Choose services"
                  selectedAriaLabel="Selected"
                  deselectAriaLabel={(option) => `Remove ${option.label}`}
                  i18nStrings={MULTISELECT_STRINGS}
                  ariaRequired
                  expandToViewport
                />
              </FormField>
            </Grid>
            {Boolean(catalogError) && (
              <Alert type="warning" header="The service list could not be loaded" statusIconAriaLabel="Warning">
                {catalogError} A short built-in list is offered instead.
              </Alert>
            )}
            {scanSize(codes.length, accountCount) > SCAN_SIZE_LIMIT && (
              <Alert type="warning" statusIconAriaLabel="Warning">
                {SCAN_SIZE_WARNING}
              </Alert>
            )}
          </SpaceBetween>
        </Form>
      </form>
    </Container>
  );
}
