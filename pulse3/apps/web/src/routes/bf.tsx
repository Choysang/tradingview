/** Pages of the legacy-feature backfill (docs/LEGACY_TRIAGE.md). Lazy-loaded per route for fast initial bundle. */
import { lazy, type ReactElement } from 'react';
import { LiveScreenerPage } from '../pages/bf/live/LiveScreenerPage';

const ThemeMapPage = lazy(() => import('../pages/bf/board/ThemeMapPage').then((m) => ({ default: m.ThemeMapPage })));
const Batch6Page = lazy(() => import('../pages/bf/batch6/Batch6Page').then((m) => ({ default: m.Batch6Page })));
const FusionPage = lazy(() => import('../pages/bf/fusion/FusionPage').then((m) => ({ default: m.FusionPage })));
const ForwardLogPage = lazy(() => import('../pages/bf/fwdlog/ForwardLogPage').then((m) => ({ default: m.ForwardLogPage })));
const BatchComparePage = lazy(() => import('../pages/bf/lab/BatchComparePage').then((m) => ({ default: m.BatchComparePage })));
const LedgerPage = lazy(() => import('../pages/bf/lab/LedgerPage').then((m) => ({ default: m.LedgerPage })));
const AutonomyOpsPage = lazy(() => import('../pages/bf/live/AutonomyOpsPage').then((m) => ({ default: m.AutonomyOpsPage })));
const EvolutionHubPage = lazy(() => import('../pages/bf/live/EvolutionHubPage').then((m) => ({ default: m.EvolutionHubPage })));
const UsersAdminPage = lazy(() => import('../pages/bf/live/UsersAdminPage').then((m) => ({ default: m.UsersAdminPage })));
const NexusHubPage = lazy(() => import('../pages/bf/nexus/NexusHubPage').then((m) => ({ default: m.NexusHubPage })));

export interface ExtRoute {
  path: string;
  label: string;
  element: ReactElement;
}

export const routesBf: ExtRoute[] = [
  { path: 'live', label: '实时选股', element: <LiveScreenerPage /> },
  { path: 'evolution', label: '自我进化总控', element: <EvolutionHubPage /> },
  { path: 'ops', label: '定时巡检与自愈', element: <AutonomyOpsPage /> },
  { path: 'users', label: '账号与权限', element: <UsersAdminPage /> },
  { path: 'nexus', label: '全域选股中枢', element: <NexusHubPage /> },
  { path: 'themes', label: '题材图谱', element: <ThemeMapPage /> },
  { path: 'lab/ledger', label: '历史实验台账', element: <LedgerPage /> },
  { path: 'lab/batch', label: '批量对比', element: <BatchComparePage /> },
  { path: 'lab/fwdlog', label: '前向实验日志', element: <ForwardLogPage /> },
  { path: 'lab/fusion', label: '融合主书', element: <FusionPage /> },
  { path: 'lab/batch6', label: '短线研究（第六批）', element: <Batch6Page /> },
];
