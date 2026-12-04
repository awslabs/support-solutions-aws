// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useLayoutEffect, useRef, useState } from 'react';

// Reports whether an element is at least minWidth pixels wide. Cloudscape breakpoints follow the browser window, but the
// side navigation can be open or closed, so layouts that depend on the room available to the content measure the content.
// Returns [ref, wide]: attach ref to the element to measure. Until the first measurement, wide is true.
export default function useIsWide(minWidth) {
  const ref = useRef(null);
  const [wide, setWide] = useState(true);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return undefined;
    const measure = (width) => setWide(width >= minWidth);
    measure(node.getBoundingClientRect().width);
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver((entries) => {
      if (entries[0]) measure(entries[0].contentRect.width);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [minWidth]);
  return [ref, wide];
}
