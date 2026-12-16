import { lazy, Suspense } from 'react';
import { QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ApiError } from './api/client';
import { DiagnosticsProvider } from './components/Diagnostics';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Shell } from './components/Shell';
import { Loading } from './components/States';
import { ToastProvider } from './components/Toast';
import { UpdatesProvider } from './hooks/useUpdates';
import { noteResponseMeta } from './hooks/useSynthetic';
import { LiveScreenerPage } from './pages/bf/live/LiveScreenerPage';
import { routesA } from './routes/extA';
import { routesB } from './routes/extB';
import { routesC } from './routes/extC';
import { routesBf } from './routes/bf';

const HomePage = lazy(() => import('./pages/HomePage').then((m) => ({ default: m.HomePage })));
const SectorPage = lazy(() => import('./pages/SectorPage').then((m) => ({ default: m.SectorPage })));
const StockPage = lazy(() => import('./pages/StockPage').then((m) => ({ default: m.StockPage })));
const StrategiesPage = lazy(() => import('./pages/StrategiesPage').then((m) => ({ default: m.StrategiesPage })));
const DataStatusPage = lazy(() => import('./pages/SmallPages').then((m) => ({ default: m.DataStatusPage })));
const PapersPage = lazy(() => import('./pages/SmallPages').then((m) => ({ default: m.PapersPage })));
const PortfolioPage = lazy(() => import('./pages/SmallPages').then((m) => ({ default: m.PortfolioPage })));

export const EXT_ROUTES = [...routesA, ...routesB, ...routesC, ...routesBf];

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    queryCache: new QueryCache({
      onSuccess: (data) => {
        const meta = (data as { meta?: { warnings?: Array<{ code: string }> } } | undefined)?.meta
          ?? (data as { pages?: Array<{ meta?: { warnings?: Array<{ code: string }> } }> } | undefined)?.pages?.[0]?.meta;
        noteResponseMeta(meta);
      },
    }),
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: true,
        retry: (count, err) => !(err instanceof ApiError && err.status >= 400 && err.status < 500) && count < 2,
        staleTime: 8_000,
      },
    },
  });
}

const client = makeQueryClient();

export function App() {
  return (
    <ErrorBoundary>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <DiagnosticsProvider>
            <BrowserRouter>
              <UpdatesProvider>
                <Suspense fallback={<Loading label="正在加载页面…" />}>
                  <Routes>
                    <Route element={<Shell />}>
                      <Route index element={<LiveScreenerPage />} />
                      <Route path="classic" element={<HomePage />} />
                      <Route path="sector/:nodeId" element={<SectorPage />} />
                      <Route path="stock/:instrumentId" element={<StockPage />} />
                      <Route path="strategies" element={<StrategiesPage />} />
                      <Route path="papers" element={<PapersPage />} />
                      <Route path="portfolio" element={<PortfolioPage />} />
                      <Route path="data" element={<DataStatusPage />} />
                      {EXT_ROUTES.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}
                      <Route path="*" element={<Navigate to="/" replace />} />
                    </Route>
                  </Routes>
                </Suspense>
              </UpdatesProvider>
            </BrowserRouter>
          </DiagnosticsProvider>
        </ToastProvider>
      </QueryClientProvider>
    </ErrorBoundary>
  );
}
