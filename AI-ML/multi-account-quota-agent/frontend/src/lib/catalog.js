// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The service catalog behind the service picker (GET /catalog), with a fallback for when the API cannot supply it.
import { asText } from './format';

const SERVICE_CODE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

// Used only when GET /catalog fails, so the pipeline can still be run for the services it was first built for.
export const FALLBACK_CATALOG = Object.freeze({
  fromApi: false,
  services: [
    { code: 'ec2', name: 'Amazon EC2', category: 'Compute', isDefault: false },
    { code: 'lambda', name: 'AWS Lambda', category: 'Compute', isDefault: true },
    { code: 'vpc', name: 'Amazon VPC', category: 'Networking', isDefault: false },
    { code: 'ebs', name: 'Amazon EBS', category: 'Storage', isDefault: false },
    { code: 'elasticloadbalancing', name: 'Elastic Load Balancing', category: 'Networking', isDefault: true },
    { code: 'dynamodb', name: 'Amazon DynamoDB', category: 'Database', isDefault: true },
    { code: 's3', name: 'Amazon S3', category: 'Storage', isDefault: false },
  ],
});

function normalizeService(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const code = asText(raw.code).trim();
  if (!SERVICE_CODE.test(code)) return null;
  return {
    code,
    name: asText(raw.name).trim() || code,
    category: asText(raw.category).trim() || 'Other',
    isDefault: raw.default === true,
  };
}

// The API answers { services: [...] } (or a bare array). Entries without a valid code are dropped and duplicates keep the first.
// Returns null when nothing usable arrived, so the caller falls back.
export function normalizeCatalog(data) {
  const raw = Array.isArray(data) ? data : data && Array.isArray(data.services) ? data.services : [];
  const seen = new Set();
  const services = [];
  raw.forEach((entry) => {
    const service = normalizeService(entry);
    if (!service || seen.has(service.code)) return;
    seen.add(service.code);
    services.push(service);
  });
  return services.length > 0 ? { fromApi: true, services } : null;
}

export const defaultServiceCodes = (catalog) => catalog.services.filter((service) => service.isDefault).map((service) => service.code);

// Options grouped by category for the Multiselect. The label is the service code, which is what the results tables show and
// the API receives; the name is the description. Codes that are selected but not in the catalog stay selectable.
export function serviceOptionGroups(catalog, extraCodes = []) {
  const byCategory = new Map();
  const add = (service) => {
    if (!byCategory.has(service.category)) byCategory.set(service.category, []);
    byCategory.get(service.category).push({ value: service.code, label: service.code, description: service.name, tags: [service.category] });
  };
  catalog.services.forEach(add);
  const known = new Set(catalog.services.map((service) => service.code));
  extraCodes.filter((code) => !known.has(code)).forEach((code) => add({ code, name: code, category: 'Other' }));
  return [...byCategory.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([label, options]) => ({ label, options: options.sort((a, b) => a.value.localeCompare(b.value)) }));
}

// The demo preset only names services the catalog offers.
export const presetCodes = (catalog, wanted) => wanted.filter((code) => catalog.services.some((service) => service.code === code));
