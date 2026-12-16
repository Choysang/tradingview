/** Extension pages owned by work group B (PEX cards). Lazy-loaded per route to keep 55kB catalog.json off initial load. */
import { lazy, type ReactElement } from 'react';

const LabPage = lazy(() => import('../pages/ext/b/LabPage').then((m) => ({ default: m.LabPage })));
const PlaybooksPage = lazy(() => import('../pages/ext/b/PlaybooksPage').then((m) => ({ default: m.PlaybooksPage })));
const ScreenPage = lazy(() => import('../pages/ext/b/ScreenPage').then((m) => ({ default: m.ScreenPage })));

export interface ExtRoute {
  path: string;
  label: string;
  element: ReactElement;
}

export const routesB: ExtRoute[] = [
  { path: 'screen', label: '问句选股', element: <ScreenPage /> },
  { path: 'playbooks', label: '战法库', element: <PlaybooksPage /> },
  { path: 'lab', label: '因子与形态', element: <LabPage /> },
];
