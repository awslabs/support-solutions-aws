// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Light and dark mode for the Cloudscape global styles, and the brand mark shared by the shell and the sign-in page.
import { applyMode, Mode } from '@cloudscape-design/global-styles';

const STORAGE_KEY = 'qs_mode';

function readStoredMode() {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return stored === Mode.Light || stored === Mode.Dark ? stored : null;
  } catch {
    return null; // storage can be blocked, for example by browser privacy settings
  }
}

function systemMode() {
  const prefersDark = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches;
  return prefersDark ? Mode.Dark : Mode.Light;
}

let currentMode = null;

// The saved choice wins. Without one, the operating system preference decides.
// public/index.html repeats this lookup in a small inline script so the mode is also right before the bundle loads.
export function getMode() {
  if (!currentMode) currentMode = readStoredMode() || systemMode();
  return currentMode;
}

// Call once before the first render so the page never paints in the wrong mode.
export function initMode() {
  const mode = getMode();
  applyMode(mode);
  return mode;
}

// Flips the mode, saves the choice and returns the new mode.
export function toggleMode() {
  const next = getMode() === Mode.Dark ? Mode.Light : Mode.Dark;
  currentMode = next;
  applyMode(next);
  try {
    window.localStorage.setItem(STORAGE_KEY, next);
  } catch {
    /* the choice applies to this tab only */
  }
  return next;
}

// A gauge: a three-quarter dial, a filled portion and a needle. The top bar and the sign-in header are dark in both color modes,
// so the strokes are light. An image cannot read Cloudscape design tokens, so this asset is the one place that uses literal colors.
const BRAND_LOGO_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32" fill="none">' +
  '<path d="M8.22 23.78A11 11 0 1 1 23.78 23.78" stroke="#ffffff" stroke-opacity="0.4" stroke-width="3" stroke-linecap="round"/>' +
  '<path d="M8.22 23.78A11 11 0 1 1 24.9 9.53" stroke="#ffffff" stroke-width="3" stroke-linecap="round"/>' +
  '<path d="M16 16L22.47 11.3" stroke="#ff9900" stroke-width="2.5" stroke-linecap="round"/>' +
  '<circle cx="16" cy="16" r="2.5" fill="#ff9900"/>' +
  '</svg>';

export const brandLogoSrc = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(BRAND_LOGO_SVG)}`;
