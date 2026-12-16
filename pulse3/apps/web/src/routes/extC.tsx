/** Extension pages owned by work group C (PEX cards). Lazy-loaded per route. */
import { lazy, type ReactElement } from 'react';

const AlertsPage = lazy(() => import('../pages/ext/c/AlertsPage').then((m) => ({ default: m.AlertsPage })));
const BooksPage = lazy(() => import('../pages/ext/c/BooksPage').then((m) => ({ default: m.BooksPage })));
const CalendarPage = lazy(() => import('../pages/ext/c/CalendarPage').then((m) => ({ default: m.CalendarPage })));
const HealthPage = lazy(() => import('../pages/ext/c/HealthPage').then((m) => ({ default: m.HealthPage })));
const SeatsPage = lazy(() => import('../pages/ext/c/SeatsPage').then((m) => ({ default: m.SeatsPage })));

export interface ExtRoute {
  path: string;
  label: string;
  element: ReactElement;
}

export const routesC: ExtRoute[] = [
  { path: 'alerts', label: '告警', element: <AlertsPage /> },
  { path: 'calendar', label: '财经日历', element: <CalendarPage /> },
  { path: 'seats', label: '龙虎榜席位', element: <SeatsPage /> },
  { path: 'books', label: '前向主书', element: <BooksPage /> },
  { path: 'health', label: '数据健康', element: <HealthPage /> },
];
