// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useLayoutEffect, useRef, useState } from 'react';
import Box from '@cloudscape-design/components/box';

// Chart series need a color value, and Cloudscape only accepts one as a string. The design token package that exports
// the status chart colors is not a dependency of this app, so the colors are read from Cloudscape itself instead:
// a hidden Box per status takes the same text-status token that StatusIndicator uses, and its computed color is read.
// That keeps the charts in step with the status icons and tables, and the values follow light and dark mode.
const PROBES = [
  { status: 'ERROR', color: 'text-status-error' },
  { status: 'WARN', color: 'text-status-warning' },
  { status: 'WATCH', color: 'text-status-info' },
];

const same = (a, b) => PROBES.every(({ status }) => a[status] === b[status]);

// Returns { colors, probe }. Render `probe` once anywhere on the page; `colors` maps a quota status to a CSS color string
// and is empty until the first layout, in which case charts fall back to the Cloudscape default palette.
export default function useStatusColors() {
  const probeRef = useRef(null);
  const [colors, setColors] = useState({});

  useLayoutEffect(() => {
    const read = () => {
      const nodes = probeRef.current ? Array.from(probeRef.current.children) : [];
      const next = {};
      PROBES.forEach(({ status }, index) => {
        const value = nodes[index] ? window.getComputedStyle(nodes[index]).color : '';
        if (value) next[status] = value;
      });
      setColors((previous) => (same(previous, next) ? previous : next));
    };
    read();
    // applyMode() switches dark mode by toggling a class on the body.
    const observer = new MutationObserver(read);
    observer.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
    return () => observer.disconnect();
  }, []);

  const probe = (
    <span hidden aria-hidden="true" ref={probeRef}>
      {PROBES.map(({ status, color }) => (
        <Box key={status} tagOverride="span" color={color}>
          {status}
        </Box>
      ))}
    </span>
  );

  return { colors, probe };
}
