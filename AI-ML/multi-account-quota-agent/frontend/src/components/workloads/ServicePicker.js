// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The services of a workload: a grouped multi-select over the catalog, and a field to add a service code the catalog does not
// list. Codes that the catalog does not list are tagged "Not in the list"; the server accepts a well-formed one with a warning.
import { forwardRef, useImperativeHandle, useMemo, useRef, useState } from 'react';
import Button from '@cloudscape-design/components/button';
import FormField from '@cloudscape-design/components/form-field';
import Input from '@cloudscape-design/components/input';
import Multiselect from '@cloudscape-design/components/multiselect';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { serviceOptionGroups } from '../../lib/catalog';
import { parseServiceCodes } from '../../lib/workloads';
import { useCatalog } from '../../lib/useCatalog';

export const NOT_IN_THE_LIST = 'Not in the list';
export const SERVICES_HELPER = 'Choose from the catalog or type a service code.';
const FIELD_I18N = { errorIconAriaLabel: 'Error' };
const MULTISELECT_I18N = { tokenLimitShowFewer: 'Show fewer services', tokenLimitShowMore: 'Show more services' };

const ServicePicker = forwardRef(function ServicePicker({ value, onChange, error, max }, ref) {
  const { catalog, loading: catalogLoading, error: catalogError } = useCatalog();
  const [typed, setTyped] = useState('');
  const [typedError, setTypedError] = useState('');
  const selectRef = useRef(null);
  useImperativeHandle(ref, () => ({ focus: () => selectRef.current && selectRef.current.focus() }));

  const known = useMemo(() => new Set(catalog.services.map((service) => service.code)), [catalog]);
  const groups = useMemo(() => serviceOptionGroups(catalog, []), [catalog]);
  const extras = useMemo(() => value.filter((code) => !known.has(code)), [value, known]);
  const options = useMemo(
    () => (extras.length > 0 ? [...groups, { label: 'Typed codes', options: extras.map((code) => ({ value: code, label: code, tags: [NOT_IN_THE_LIST] })) }] : groups),
    [groups, extras]
  );
  // Tokens show the code alone; a code the catalog does not list says so.
  const selectedOptions = useMemo(
    () => value.map((code) => (known.has(code) ? { value: code, label: code } : { value: code, label: code, tags: [NOT_IN_THE_LIST] })),
    [value, known]
  );

  const add = () => {
    const { codes, invalid } = parseServiceCodes(typed);
    if (codes.length === 0) {
      setTypedError('Enter a service code.');
      return;
    }
    if (invalid.length > 0) {
      setTypedError(`"${invalid[0]}" is not a valid service code. Use letters, digits, dots, hyphens and underscores.`);
      return;
    }
    setTyped('');
    setTypedError('');
    onChange([...new Set([...value, ...codes])]);
  };

  return (
    <SpaceBetween size="s">
      <FormField
        label="Services"
        description={SERVICES_HELPER}
        constraintText={max ? `Choose one to ${max} services.` : undefined}
        errorText={error}
        i18nStrings={FIELD_I18N}
      >
        <Multiselect
          ref={selectRef}
          options={options}
          selectedOptions={selectedOptions}
          onChange={({ detail }) => onChange(detail.selectedOptions.map((option) => option.value))}
          statusType={catalogLoading ? 'loading' : catalogError ? 'error' : 'finished'}
          loadingText="Loading services"
          errorText={catalogError}
          filteringType="auto"
          filteringPlaceholder="Find a service"
          filteringAriaLabel="Find a service"
          placeholder="Choose services"
          selectedAriaLabel="Selected"
          deselectAriaLabel={(option) => `Remove ${option.label}`}
          tokenLimit={6}
          keepOpen
          i18nStrings={MULTISELECT_I18N}
          ariaLabel="Services"
        />
      </FormField>
      <FormField label="Add another service code" errorText={typedError} i18nStrings={FIELD_I18N}>
        <SpaceBetween direction="horizontal" size="xs" alignItems="start">
          <Input
            value={typed}
            onChange={({ detail }) => {
              setTyped(detail.value);
              setTypedError('');
            }}
            onKeyDown={({ detail }) => {
              if (detail.key === 'Enter') add();
            }}
            placeholder="for example mediaconnect"
            ariaLabel="Add another service code"
          />
          <Button onClick={add} formAction="none">
            Add
          </Button>
        </SpaceBetween>
      </FormField>
    </SpaceBetween>
  );
});

export default ServicePicker;
