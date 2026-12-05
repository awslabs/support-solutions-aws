// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Application root: boot sequence, Cognito session, hash routing, shared state and the page shell.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import { I18nProvider } from '@cloudscape-design/components/i18n';
import enMessages from '@cloudscape-design/components/i18n/messages/all.en';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Spinner from '@cloudscape-design/components/spinner';
import AppShell from './components/AppShell';
import { AccountDirectoryProvider } from './components/accounts/AccountDirectory';
import { resetChat } from './components/chat/chatStore';
import { clearHistory } from './components/chat/storage';
import { WorkloadDirectoryProvider, useWorkloadDirectory } from './components/workloads/WorkloadDirectory';
import AboutPage from './pages/AboutPage';
import AccountsPage from './pages/AccountsPage';
import ChatPage from './pages/ChatPage';
import ConfigErrorPage from './pages/ConfigErrorPage';
import DashboardPage from './pages/DashboardPage';
import LoginPage from './pages/LoginPage';
import PipelinePage from './pages/PipelinePage';
import RunsPage from './pages/RunsPage';
import WorkloadDashboardPage from './pages/WorkloadDashboardPage';
import WorkloadFormPage from './pages/WorkloadFormPage';
import WorkloadsPage from './pages/WorkloadsPage';
import {
  AuthError,
  discardLoginAttempt,
  exchangeCode,
  getIdentity,
  getValidIdToken,
  hasStoredSession,
  isApprover,
  logout,
  onSessionExpired,
  takeReturnHash,
} from './lib/auth';
import { CONFIG, getConfigError, loadConfig } from './lib/config';
import { adoptSessionOwner, clearSessionId, deleteServerSession, getSessionId } from './lib/session';
import { hashFor, pageBreadcrumbs, pageLabel, parseHash } from './lib/routes';
import { initMode } from './lib/theme';

// Apply the saved or system color mode before the first render so the page never paints in the wrong mode.
initMode();

// Default English strings for every Cloudscape component. Explicit labels on individual components still take precedence.
const I18N_MESSAGES = [enMessages];

const MAX_RUN_HISTORY = 20;
const MAX_NOTIFICATIONS = 3;
const NOTIFICATION_TIMEOUT_MS = 6000;
const SIGN_OUT_WAIT_MS = 1500;
const NOTIFICATION_TYPES = ['success', 'error', 'warning', 'info'];
const routeFromLocation = () => parseHash(window.location.hash);

// ---------------------------------------------------------------------------
// Boot: load /config.json, finish a Cognito redirect if there is one, then read the session.
// It runs once per page load, so a repeated effect run reuses the same result instead of spending the one-time code twice.
// ---------------------------------------------------------------------------
let bootPromise = null;

const SIGNED_OUT = { phase: 'ready', configError: null, user: null, signInFailed: false, expired: false };

// A different person signing in on this tab must not inherit the previous person's chat or session.
function dropForeignChat(sub) {
  if (!adoptSessionOwner(sub)) return;
  clearHistory();
  resetChat();
}

async function runBoot() {
  await loadConfig();
  const configError = getConfigError();
  if (configError) return { ...SIGNED_OUT, phase: 'config-error', configError };

  let signInFailed = false;
  let returnHash = '';
  const params = new URLSearchParams(window.location.search);
  const code = params.get('code');
  if (code || params.get('error')) {
    if (code) {
      try {
        signInFailed = !(await exchangeCode(code, params.get('state')));
      } catch {
        signInFailed = true;
      }
    } else {
      signInFailed = true;
    }
    // After a sign-in that worked, go on to the page the visitor came for; otherwise the sign-in attempt is over.
    if (signInFailed) discardLoginAttempt();
    else returnHash = takeReturnHash();
    window.history.replaceState({}, '', `/${returnHash}`);
  }

  if (!hasStoredSession()) return { ...SIGNED_OUT, signInFailed };
  try {
    // Renews an expired or nearly expired token before the first request is made.
    await getValidIdToken();
  } catch (err) {
    if (err instanceof AuthError && err.code === 'expired') return { ...SIGNED_OUT, expired: true };
    // The sign-in service is unreachable: keep the session; the first request reports the problem.
  }
  const user = getIdentity();
  if (!user) return { ...SIGNED_OUT, signInFailed };
  dropForeignChat(user.sub);
  return { ...SIGNED_OUT, user };
}

function boot() {
  if (!bootPromise) {
    bootPromise = runBoot().catch(() => SIGNED_OUT);
  }
  return bootPromise;
}

// ---------------------------------------------------------------------------
// Error boundary: one page failing must not take the whole console down.
// ---------------------------------------------------------------------------
class PageErrorBoundary extends React.Component {
  state = { error: null };

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error('Multi-Account Quota Agent render error', error, info && info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const alert = (
      <Alert type="error" header="This page could not be displayed" action={<Button onClick={() => window.location.reload()}>Reload</Button>}>
        <SpaceBetween size="xs">
          <span>An unexpected error occurred while rendering this page. Reload to try again.</span>
          <Box variant="small" color="inherit">
            {String((error && error.message) || error)}
          </Box>
        </SpaceBetween>
      </Alert>
    );
    return this.props.standalone ? <Box padding="l">{alert}</Box> : alert;
  }
}

function BootScreen() {
  return (
    // Cloudscape has no prop for centering content in the viewport.
    <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
      <Spinner size="large" nativeAttributes={{ role: 'status', 'aria-label': 'Loading' }} />
    </div>
  );
}

// The same place keeps the same object, so an effect keyed on the route does not run again.
const keepIfSame = (previous, next) => (hashFor(previous) === hashFor(next) ? previous : next);

// The shell inside the providers: the third breadcrumb of a workload route is the workload's name.
function ConsoleShell({ route, children, ...shellProps }) {
  const { workloads } = useWorkloadDirectory();
  const workloadName = useMemo(() => {
    const found = route.workloadId ? workloads.find((workload) => workload.workloadId === route.workloadId) : null;
    return found ? found.name : '';
  }, [route.workloadId, workloads]);
  const breadcrumbs = useMemo(() => pageBreadcrumbs(route, workloadName), [route, workloadName]);
  return (
    <AppShell {...shellProps} activeRoute={route} breadcrumbs={breadcrumbs}>
      {children}
    </AppShell>
  );
}

// ---------------------------------------------------------------------------
// App
// ---------------------------------------------------------------------------
export default function App() {
  const [session, setSession] = useState({ ...SIGNED_OUT, phase: 'booting' });
  const [activeRoute, setActiveRoute] = useState(routeFromLocation);
  const [runHistory, setRunHistory] = useState([]);
  const [notifications, setNotifications] = useState([]);
  const timers = useRef(new Map());
  const notificationCount = useRef(0);
  const scrolledOnce = useRef(false);
  const { phase, user } = session;
  const approver = isApprover(user);

  // Boot sequence.
  useEffect(() => {
    let active = true;
    boot().then((result) => {
      if (!active) return;
      setSession(result);
      // A sign-in can put the visitor on the page they came for (a shared link): follow the address bar.
      setActiveRoute((previous) => keepIfSame(previous, routeFromLocation()));
    });
    return () => {
      active = false;
    };
  }, []);

  // The API layer reports a session that cannot be renewed: go back to the sign-in page with a notice.
  useEffect(
    () =>
      onSessionExpired(() => {
        setSession((previous) => (previous.user ? { ...previous, user: null, expired: true } : previous));
      }),
    []
  );

  // Hash routing: the hash is the source of truth, so the back button and shared links work.
  useEffect(() => {
    const onHashChange = () => setActiveRoute((previous) => keepIfSame(previous, routeFromLocation()));
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  // `target` is a page id ('chat', '#/chat', 'workloads/shop-ab12') or a route object of lib/routes.js.
  const navigate = useCallback((target) => {
    const next = typeof target === 'string' ? parseHash(`#/${target.replace(/^#?\/?/, '')}`) : parseHash(hashFor(target));
    const hash = hashFor(next);
    if (window.location.hash === hash) {
      setActiveRoute((previous) => keepIfSame(previous, next));
    } else {
      window.location.hash = hash; // fires hashchange, which updates the state
    }
  }, []);

  // Keep the address bar canonical (#/dashboard instead of an empty or unknown hash) without adding history entries.
  // A valid nested hash such as #/workloads/abc-1234 is already canonical and is left as it is.
  const routeKey = hashFor(activeRoute);
  useEffect(() => {
    if (user && window.location.hash !== routeKey) {
      window.history.replaceState(null, '', routeKey);
    }
  }, [user, routeKey]);

  // A new page starts at the top.
  useEffect(() => {
    if (!scrolledOnce.current) {
      scrolledOnce.current = true;
      return;
    }
    window.scrollTo(0, 0);
  }, [routeKey]);

  useEffect(() => {
    if (phase === 'booting') return;
    const appName = CONFIG.branding.appName;
    if (phase === 'config-error') document.title = `Configuration error - ${appName}`;
    else if (!user) document.title = `Sign in - ${appName}`;
    else document.title = `${pageLabel(activeRoute.page)} - ${appName}`;
  }, [phase, user, activeRoute.page]);

  // Run history: newest first, capped. Pages can pass a value or an updater, like a normal state setter.
  const updateRunHistory = useCallback((next) => {
    setRunHistory((previous) => {
      const value = typeof next === 'function' ? next(previous) : next;
      return Array.isArray(value) ? value.slice(0, MAX_RUN_HISTORY) : previous;
    });
  }, []);

  // Notifications: dismissible Flashbar items that remove themselves after a few seconds.
  const dismissNotification = useCallback((id) => {
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
    setNotifications((previous) => previous.filter((item) => item.id !== id));
  }, []);

  const notify = useCallback(
    ({ type = 'info', content } = {}) => {
      if (!content) return;
      const flashType = NOTIFICATION_TYPES.includes(type) ? type : 'info';
      notificationCount.current += 1;
      const id = `qs-notification-${notificationCount.current}`;
      const item = {
        id,
        type: flashType,
        content,
        dismissible: true,
        dismissLabel: 'Dismiss notification',
        ariaRole: flashType === 'error' || flashType === 'warning' ? 'alert' : 'status',
        onDismiss: () => dismissNotification(id),
      };
      setNotifications((previous) => [item, ...previous].slice(0, MAX_NOTIFICATIONS));
      timers.current.set(
        id,
        setTimeout(() => dismissNotification(id), NOTIFICATION_TIMEOUT_MS)
      );
    },
    [dismissNotification]
  );

  useEffect(() => {
    const pending = timers.current;
    return () => {
      pending.forEach((timer) => clearTimeout(timer));
      pending.clear();
    };
  }, []);

  // The chat history and session id are kept in sessionStorage, so they are cleared here or the next person to sign in on
  // this tab would inherit them. The server-side conversation is deleted too, but sign-out never waits long for it.
  const handleSignOut = useCallback(async () => {
    const sessionId = getSessionId();
    clearHistory();
    resetChat();
    clearSessionId();
    await Promise.race([deleteServerSession(sessionId).catch(() => undefined), new Promise((resolve) => setTimeout(resolve, SIGN_OUT_WAIT_MS))]);
    logout();
  }, []);

  let content;
  if (phase === 'booting') {
    content = <BootScreen />;
  } else if (phase === 'config-error') {
    content = <ConfigErrorPage message={session.configError} />;
  } else if (!user) {
    content = <LoginPage signInFailed={session.signInFailed} sessionExpired={session.expired} />;
  } else {
    let page;
    switch (activeRoute.page) {
      case 'pipeline':
        page = <PipelinePage runHistory={runHistory} setRunHistory={updateRunHistory} notify={notify} />;
        break;
      case 'chat':
        page = <ChatPage notify={notify} />;
        break;
      case 'runs':
        page = <RunsPage runHistory={runHistory} />;
        break;
      case 'accounts':
        page = <AccountsPage approver={approver} notify={notify} />;
        break;
      case 'workloads':
        if (activeRoute.view === 'new' || activeRoute.view === 'edit') {
          page = <WorkloadFormPage workloadId={activeRoute.workloadId} approver={approver} notify={notify} onNavigate={navigate} />;
        } else if (activeRoute.view === 'detail') {
          page = <WorkloadDashboardPage workloadId={activeRoute.workloadId} approver={approver} notify={notify} onNavigate={navigate} />;
        } else {
          page = <WorkloadsPage approver={approver} notify={notify} onNavigate={navigate} />;
        }
        break;
      case 'about':
        page = <AboutPage />;
        break;
      default:
        page = <DashboardPage runHistory={runHistory} onNavigate={navigate} approver={approver} notify={notify} />;
    }
    content = (
      <AccountDirectoryProvider user={user}>
        <WorkloadDirectoryProvider user={user}>
          <ConsoleShell
            user={user}
            route={activeRoute}
            onNavigate={navigate}
            onSignOut={handleSignOut}
            notifications={notifications}
          >
            <PageErrorBoundary key={routeKey}>{page}</PageErrorBoundary>
          </ConsoleShell>
        </WorkloadDirectoryProvider>
      </AccountDirectoryProvider>
    );
  }

  return (
    <I18nProvider locale="en" messages={I18N_MESSAGES}>
      <PageErrorBoundary standalone>{content}</PageErrorBoundary>
    </I18nProvider>
  );
}
