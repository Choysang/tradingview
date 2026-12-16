/**
 * Unified HTTP transport for Pulse 3 extension (/v1/x/*) and backfill (/v1/x/bf/*) endpoints.
 *
 * Consolidates previously duplicated fetch/query/ApiError wrappers across ext/{a,b,c} and bf/* modules:
 * - Always uses `credentials: 'same-origin'` (same cookie session as the core openapi-fetch client)
 * - Encodes object/array query parameters as JSON text and omits null/undefined
 * - Preserves AbortError, converts network errors to ApiError(0), and maps non-2xx responses to ApiError
 */
import { ApiError, newIdempotencyKey } from './client';
import type { Envelope, ErrorBody, ResponseMeta } from './types';
import { API_ORIGIN } from '../config';

export type QueryParams = Record<string, unknown>;

export function encodeQueryValue(v: unknown): string {
  return typeof v === 'object' ? JSON.stringify(v) : String(v);
}

export function encodeQuery(params: QueryParams, omitEmpty = false): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null) continue;
    if (omitEmpty && v === '') continue;
    sp.append(k, encodeQueryValue(v));
  }
  return sp.toString();
}

type ErrBody = { error?: ErrorBody; meta?: ResponseMeta } | null;
const asErrBody = (b: unknown): ErrBody => (typeof b === 'object' && b !== null ? (b as ErrBody) : null);

export interface ExtRequestOptions {
  query?: QueryParams;
  omitEmpty?: boolean;
  body?: unknown;
  idempotencyKey?: string;
  withIdempotency?: boolean;
  signal?: AbortSignal;
  requireData?: boolean;
}

export async function extRequest<T>(
  method: 'GET' | 'POST' | 'DELETE',
  fullPath: string,
  opts: ExtRequestOptions = {},
): Promise<Envelope<T>> {
  const qs = opts.query ? encodeQuery(opts.query, opts.omitEmpty) : '';
  const url = `${API_ORIGIN}${fullPath}${qs ? `?${qs}` : ''}`;
  const headers: Record<string, string> = { Accept: 'application/json' };
  const hasBody = method === 'POST' && opts.body !== undefined;
  if (hasBody || (method === 'POST' && opts.withIdempotency)) {
    headers['Content-Type'] = 'application/json';
  }
  if (opts.withIdempotency || opts.idempotencyKey) {
    headers['Idempotency-Key'] = opts.idempotencyKey ?? newIdempotencyKey();
  }
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers,
      credentials: 'same-origin',
      body: hasBody ? JSON.stringify(opts.body) : method === 'POST' && opts.withIdempotency ? '{}' : undefined,
      signal: opts.signal,
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e;
    throw new ApiError(0, null, '网络不可用或服务无响应');
  }
  let parsed: unknown = null;
  try {
    parsed = await res.json();
  } catch {
    parsed = null;
  }
  const errBody = asErrBody(parsed);
  if (!res.ok || errBody?.error) {
    throw new ApiError(res.status, errBody);
  }
  if (
    opts.requireData !== false &&
    (typeof parsed !== 'object' || parsed === null || !('data' in parsed))
  ) {
    throw new ApiError(res.status, null, '服务返回了无法识别的内容');
  }
  return parsed as Envelope<T>;
}
