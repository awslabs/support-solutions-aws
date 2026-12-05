// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The notices at the top of a workload dashboard, in the order of docs/WORKLOADS.md, section 6 (lib/workloads.js dashboardBanners).
import Alert from '@cloudscape-design/components/alert';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { dashboardBanners } from '../../lib/workloads';

export default function WorkloadBanners({ dashboard, canScan }) {
  const banners = dashboardBanners({ dashboard, canScan });
  if (banners.length === 0) return null;
  return (
    <SpaceBetween size="xs">
      {banners.map((banner) => (
        <Alert key={banner.id} type={banner.type} header={banner.header} data-testid={`banner-${banner.id}`}>
          {banner.text}
        </Alert>
      ))}
    </SpaceBetween>
  );
}
