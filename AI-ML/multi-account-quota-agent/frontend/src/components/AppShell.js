// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Console-style frame: top bar, side navigation, breadcrumbs and notifications around the active page.
import { useRef, useState } from 'react';
import AppLayout from '@cloudscape-design/components/app-layout';
import Badge from '@cloudscape-design/components/badge';
import BreadcrumbGroup from '@cloudscape-design/components/breadcrumb-group';
import Flashbar from '@cloudscape-design/components/flashbar';
import SideNavigation from '@cloudscape-design/components/side-navigation';
import TopNavigation from '@cloudscape-design/components/top-navigation';
import { CONFIG } from '../lib/config';
import { DEFAULT_PAGE, PAGES, pageBreadcrumbs, pageHref, pageLabel, routeFromHref } from '../lib/routes';
import { brandLogoSrc, getMode, toggleMode } from '../lib/theme';

// Routing lives in lib/routes.js (pure and tested on its own); these names stay importable from here, as other pages use pageHref.
export { DEFAULT_PAGE, PAGES, pageBreadcrumbs, pageHref, pageLabel };
// The brand links point at the app root. It differs from the Dashboard item's href, so only that item is marked as the current page.
const HOME_HREF = '#/';

const NAV_ITEMS = PAGES.map(({ id, label }) => ({
  type: 'link',
  text: label,
  href: pageHref(id),
  info: id === 'chat' ? <Badge color="blue">AI</Badge> : undefined,
}));

const TOP_NAV_I18N = {
  overflowMenuTriggerText: 'More',
  overflowMenuTitleText: 'All',
  overflowMenuBackIconAriaLabel: 'Back',
  overflowMenuDismissIconAriaLabel: 'Close menu',
};

const LAYOUT_LABELS = {
  navigation: 'Side navigation',
  navigationToggle: 'Open side navigation',
  navigationClose: 'Close side navigation',
  notifications: 'Notifications',
};

const FLASHBAR_I18N = {
  ariaLabel: 'Notifications',
  errorIconAriaLabel: 'Error',
  infoIconAriaLabel: 'Information',
  inProgressIconAriaLabel: 'In progress',
  successIconAriaLabel: 'Success',
  warningIconAriaLabel: 'Warning',
};

// `activeRoute` is a route of lib/routes.js; `activePage` (a page id) is still accepted. A nested route, such as one workload,
// marks its page in the side navigation. `onNavigate` receives the route a followed link stands for.
export default function AppShell({ user, activeRoute, activePage, onNavigate, onSignOut, notifications, breadcrumbs, children }) {
  const layoutRef = useRef(null);
  const [mode, setMode] = useState(getMode);
  const appName = CONFIG.branding.appName;
  const email = (user && user.email) || 'User';
  const otherMode = mode === 'dark' ? 'light' : 'dark';

  // Links use real hrefs so they open in a new tab; a plain click is routed in place instead.
  const followLink = (event, href) => {
    const target = routeFromHref(href);
    if (!target) return;
    event.preventDefault();
    onNavigate(target);
    if (layoutRef.current) layoutRef.current.closeNavigationIfNecessary();
  };

  const current = activeRoute || activePage || DEFAULT_PAGE;
  const crumbs = breadcrumbs && breadcrumbs.length > 0 ? breadcrumbs : pageBreadcrumbs(current);

  const utilities = [
    {
      type: 'button',
      iconName: 'light-dark',
      title: `Switch to ${otherMode} mode`,
      ariaLabel: `Switch to ${otherMode} mode`,
      onClick: () => setMode(toggleMode()),
    },
    {
      type: 'menu-dropdown',
      text: email,
      iconName: 'user-profile',
      ariaLabel: `User menu for ${email}`,
      items: [{ id: 'sign-out', text: 'Sign out' }],
      onItemClick: ({ detail }) => {
        if (detail.id === 'sign-out') onSignOut();
      },
    },
  ];

  return (
    <>
      {/* Cloudscape has no prop to pin the top bar, so the wrapper carries the sticky position and the id that AppLayout measures. */}
      <div id="qs-top-nav" style={{ position: 'sticky', top: 0, zIndex: 1002 }}>
        <TopNavigation
          identity={{
            href: HOME_HREF,
            title: appName,
            logo: { src: brandLogoSrc, alt: appName },
            onFollow: (event) => followLink(event, HOME_HREF),
          }}
          utilities={utilities}
          i18nStrings={TOP_NAV_I18N}
        />
      </div>
      <AppLayout
        ref={layoutRef}
        headerSelector="#qs-top-nav"
        contentType="default"
        navigationWidth={240}
        toolsHide
        stickyNotifications
        ariaLabels={LAYOUT_LABELS}
        navigation={
          <SideNavigation
            header={{ text: appName, href: HOME_HREF }}
            activeHref={pageHref(typeof current === 'string' ? current : current.page)}
            items={NAV_ITEMS}
            onFollow={(event) => followLink(event, event.detail.href)}
          />
        }
        breadcrumbs={
          <BreadcrumbGroup
            items={crumbs}
            ariaLabel="Breadcrumbs"
            expandAriaLabel="Show path"
            onFollow={(event) => followLink(event, event.detail.href)}
          />
        }
        notifications={<Flashbar items={notifications || []} i18nStrings={FLASHBAR_I18N} />}
        content={children}
      />
    </>
  );
}
