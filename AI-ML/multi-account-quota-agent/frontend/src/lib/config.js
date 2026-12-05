// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Runtime configuration. /config.json is fetched at boot so one build artifact works in every environment.
export const CONFIG = {
  apiEndpoint: '',
  cognito: { domain: '', clientId: '' },
  branding: { appName: 'Multi-Account Quota Agent', tagline: 'Agentic quota intelligence' },
};

let configError = null;

export async function loadConfig() {
  try {
    const res = await fetch('/config.json', { cache: 'no-store' });
    if (!res.ok) throw new Error(`/config.json returned HTTP ${res.status}`);
    let json;
    try {
      json = await res.json();
    } catch {
      // A host that falls back to the app page for unknown paths answers with HTML when the file is missing.
      throw new Error('/config.json did not contain JSON. The host may be serving the app page in its place.');
    }
    if (!json || typeof json !== 'object' || !json.apiEndpoint) throw new Error('/config.json has no apiEndpoint');
    CONFIG.apiEndpoint = String(json.apiEndpoint).replace(/\/+$/, '');
    CONFIG.cognito = { ...CONFIG.cognito, ...(json.cognito || {}) };
    CONFIG.branding = { ...CONFIG.branding, ...(json.branding || {}) };
    configError = null;
  } catch (e) {
    configError = e.message || String(e);
  }
  return configError;
}

export function getConfigError() {
  return configError;
}
