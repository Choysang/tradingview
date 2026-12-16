/** Extension pages owned by work group A (PEX cards). Lazy-loaded per route. */
import { lazy, type ReactElement } from 'react';

const MarketPage = lazy(() => import('../pages/ext/a/MarketPage').then((m) => ({ default: m.MarketPage })));
const RegimePage = lazy(() => import('../pages/ext/a/RegimePage').then((m) => ({ default: m.RegimePage })));
const SectorDetailPage = lazy(() => import('../pages/ext/a/SectorDetailPage').then((m) => ({ default: m.SectorDetailPage })));
const TrackRecordPage = lazy(() => import('../pages/ext/a/TrackRecordPage').then((m) => ({ default: m.TrackRecordPage })));

export interface ExtRoute {
  path: string;
  label: string;
  element: ReactElement;
}

export const routesA: ExtRoute[] = [
  { path: 'market', label: '市场总览', element: <MarketPage /> },
  { path: 'regime', label: '市场周期', element: <RegimePage /> },
  { path: 'track-record', label: '榜单战绩', element: <TrackRecordPage /> },
  { path: 'sector-detail', label: '板块详情', element: <SectorDetailPage /> },
];
