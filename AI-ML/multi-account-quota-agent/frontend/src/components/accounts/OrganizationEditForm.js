// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Edit an organization: the name, the scope, the defaults and the OU rules. The whole configuration is sent again (PUT replaces
// it); the import state, the sync state and the external ID are never touched by an edit. A change reaches the imported
// accounts at the next sync.
import { useEffect, useMemo, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Checkbox from '@cloudscape-design/components/checkbox';
import Container from '@cloudscape-design/components/container';
import FormField from '@cloudscape-design/components/form-field';
import Header from '@cloudscape-design/components/header';
import Input from '@cloudscape-design/components/input';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { buildOrganizationBody, organizationToForm, validateOrganization, validateRules } from '../../lib/accounts';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchOus, registerOrganization } from '../../lib/endpoints';
import { FIELD_I18N, OrganizationScopeFields } from './OrganizationFields';
import AnnouncedAlert from '../shared/AnnouncedAlert';
import OuRulesEditor from './OuRulesEditor';

/**
 * @param {object} organization The normalized organization to edit.
 * @param {Function} onSaved Called with the saved organization.
 * @param {Function} onCancel Called when the form is closed without saving.
 */
export default function OrganizationEditForm({ organization, onSaved, onCancel }) {
  const [form, setForm] = useState(() => organizationToForm(organization));
  const [errors, setErrors] = useState({});
  const [saving, setSaving] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [ous, setOus] = useState([]);
  const ruleErrors = useMemo(() => validateRules(form.rules), [form.rules]);

  useEffect(() => {
    let current = true;
    Promise.resolve()
      .then(() => fetchOus(organization.orgId))
      .then((tree) => {
        if (current && Array.isArray(tree)) setOus(tree);
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [organization.orgId]);

  const save = async () => {
    const found = validateOrganization(organization.orgId, form);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setSaving(true);
    setSubmitError('');
    try {
      const result = await registerOrganization(organization.orgId, buildOrganizationBody(form, { discoveryRoleArn: organization.discovery.roleArn }));
      onSaved(result);
    } catch (err) {
      setSubmitError(friendlyNetworkMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Container
      header={
        <Header variant="h2" description={`Organization ${organization.orgId}`}>
          {`Edit ${organization.alias}`}
        </Header>
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onCancel}>
              Cancel
            </Button>
            <Button variant="primary" loading={saving} loadingText="Saving" onClick={save}>
              Save changes
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="l">
        {Boolean(submitError) && (
          <AnnouncedAlert type="error" header="The changes could not be saved" statusIconAriaLabel="Error">
            {submitError}
          </AnnouncedAlert>
        )}
        <FormField label="Name" errorText={errors.alias} i18nStrings={FIELD_I18N}>
          <Input value={form.alias} onChange={({ detail }) => setForm((previous) => ({ ...previous, alias: detail.value }))} autoComplete={false} ariaRequired />
        </FormField>
        <OrganizationScopeFields form={form} setForm={setForm} errors={errors} ous={ous} />
        <Checkbox checked={form.syncEnabled} onChange={({ detail }) => setForm((previous) => ({ ...previous, syncEnabled: detail.checked }))}>
          Run the scheduled sync
        </Checkbox>
        <SpaceBetween size="xs">
          <OuRulesEditor rows={form.rules} onChange={(rules) => setForm((previous) => ({ ...previous, rules }))} errors={ruleErrors} ous={ous} />
          {errors.rules && (
            <Alert type="error" statusIconAriaLabel="Error">
              {errors.rules}
            </Alert>
          )}
        </SpaceBetween>
        <Alert type="info" statusIconAriaLabel="Info">
          A change reaches the imported accounts at the next sync. A sync never gives an existing account access for more groups on its own; if a change would, the
          sync holds it back and asks you to confirm.
        </Alert>
      </SpaceBetween>
    </Container>
  );
}
