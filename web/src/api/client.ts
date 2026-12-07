// The one place the app talks to the Wax API. Every screen goes through `api`.
// Same origin, JSON, bearer token on everything except register and health.

import type {
  ChatHistoryResponse,
  ChatResponse,
  FeedbackResponse,
  Mix,
  PicksRequest,
  PicksResponse,
  PicksStatus,
  PlaylistImportResponse,
  ProfileSummary,
  RegisterResponse,
  SavedList,
  SavedPick,
  Verdict,
} from "./types";

export type ApiErrorKind =
  /** The server answered with an error status. */
  | "http"
  /** The request never got an answer (offline, DNS, connection reset). */
  | "network"
  /** The server answered 2xx but not with the JSON we expected. */
  | "bad-response";

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number;
  readonly detail: string | null;
  /** Seconds, from the Retry-After header, when present. */
  readonly retryAfter: number | null;

  constructor(opts: {
    kind: ApiErrorKind;
    status?: number;
    detail?: string | null;
    retryAfter?: number | null;
    message?: string;
  }) {
    super(opts.message ?? opts.detail ?? `${opts.kind} error${opts.status ? ` ${opts.status}` : ""}`);
    this.name = "ApiError";
    this.kind = opts.kind;
    this.status = opts.status ?? 0;
    this.detail = opts.detail ?? null;
    this.retryAfter = opts.retryAfter ?? null;
  }
}

export function isApiError(e: unknown, status?: number): e is ApiError {
  return e instanceof ApiError && (status === undefined || e.status === status);
}

export interface TokenStore {
  get(): string | null;
  set(token: string): void;
  clear(): void;
}

const TOKEN_KEY = "wax.token";

export function localTokenStore(key = TOKEN_KEY): TokenStore {
  const ls = (): Storage | null => {
    try {
      return globalThis.localStorage ?? null;
    } catch {
      return null;
    }
  };
  return {
    get: () => ls()?.getItem(key) ?? null,
    set: (t) => ls()?.setItem(key, t),
    clear: () => ls()?.removeItem(key),
  };
}

/** Parse a Retry-After header: delay-seconds or an HTTP date. */
export function parseRetryAfter(value: string | null, now = Date.now()): number | null {
  if (!value) return null;
  const trimmed = value.trim();
  if (/^\d+$/.test(trimmed)) return Number(trimmed);
  const at = Date.parse(trimmed);
  if (Number.isNaN(at)) return null;
  return Math.max(0, Math.ceil((at - now) / 1000));
}

function detailFrom(body: unknown): string | null {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    // FastAPI validation errors: [{msg, loc, ...}]
    if (Array.isArray(d)) {
      const msgs = d
        .map((x) => (x && typeof x === "object" && "msg" in x ? String((x as { msg: unknown }).msg) : null))
        .filter((m): m is string => !!m);
      if (msgs.length) return msgs.join("; ");
    }
  }
  return null;
}

export interface ClientOptions {
  baseUrl?: string;
  fetch?: typeof fetch;
  tokens?: TokenStore;
  /** Called after a 401 has cleared the stored token. */
  onUnauthorized?: () => void;
}

export function createClient(opts: ClientOptions = {}) {
  const baseUrl = opts.baseUrl ?? "";
  const tokens = opts.tokens ?? localTokenStore();
  let onUnauthorized = opts.onUnauthorized;
  const doFetch: typeof fetch = (...args) => (opts.fetch ?? globalThis.fetch)(...args);

  async function request<T>(
    method: string,
    path: string,
    body?: unknown,
    { auth = true }: { auth?: boolean } = {},
  ): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (auth) {
      const token = tokens.get();
      if (token) headers.Authorization = `Bearer ${token}`;
    }

    let res: Response;
    try {
      res = await doFetch(baseUrl + path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (e) {
      throw new ApiError({ kind: "network", message: e instanceof Error ? e.message : "Network error" });
    }

    if (res.status === 204) return undefined as T;

    const text = await res.text().catch(() => "");
    let parsed: unknown = undefined;
    let isJson = false;
    if (text) {
      try {
        parsed = JSON.parse(text);
        isJson = true;
      } catch {
        isJson = false;
      }
    }

    if (!res.ok) {
      if (res.status === 401 && auth) {
        tokens.clear();
        onUnauthorized?.();
      }
      throw new ApiError({
        kind: "http",
        status: res.status,
        detail: isJson ? detailFrom(parsed) : null,
        retryAfter: parseRetryAfter(res.headers.get("Retry-After")),
      });
    }

    // A 2xx that is not JSON (for example the SPA's index.html for a route the
    // server does not have yet) is not a usable answer.
    if (!isJson) {
      throw new ApiError({ kind: "bad-response", status: res.status, message: "The server did not answer with JSON." });
    }
    return parsed as T;
  }

  return {
    tokens,
    setOnUnauthorized(fn: (() => void) | undefined) {
      onUnauthorized = fn;
    },
    hasToken: () => !!tokens.get(),

    async register(): Promise<RegisterResponse> {
      const r = await request<RegisterResponse>("POST", "/v1/register", undefined, { auth: false });
      if (!r || typeof r.token !== "string" || !r.token) {
        throw new ApiError({ kind: "bad-response", status: 201, message: "Registration returned no token." });
      }
      tokens.set(r.token);
      return r;
    },
    onboard: (loved_artists: string[], mix?: Mix) =>
      request<ProfileSummary>("POST", "/v1/onboarding", mix ? { loved_artists, mix } : { loved_artists }),
    importPlaylist: (url: string, opts?: { mix?: Mix; build_picks?: boolean }) =>
      request<PlaylistImportResponse>("POST", "/v1/playlist", { url, ...opts }),
    chatHistory: () => request<ChatHistoryResponse>("GET", "/v1/chat/history"),
    chat: (message: string) => request<ChatResponse>("POST", "/v1/chat", { message }),
    resetChat: () => request<void>("POST", "/v1/chat/reset"),
    profile: () => request<ProfileSummary>("GET", "/v1/profile"),
    addArtists: (loved_artists: string[]) =>
      request<ProfileSummary>("POST", "/v1/profile/artists", { loved_artists }),
    removeArtist: (name: string) =>
      request<ProfileSummary>("DELETE", `/v1/profile/artists?name=${encodeURIComponent(name)}`),
    setMix: (mix: Mix) => request<ProfileSummary>("PUT", "/v1/profile/mix", { mix }),
    picksStatus: () => request<PicksStatus>("GET", "/v1/picks/status"),
    picks: (req: PicksRequest = {}) => request<PicksResponse>("POST", "/v1/picks", req),
    feedback: (artist_name: string, verdict: Verdict) =>
      request<FeedbackResponse>("POST", "/v1/feedback", { artist_name, verdict }),
    saved: () => request<SavedList>("GET", "/v1/saved"),
    save: (pick_id: string) => request<SavedPick>("POST", "/v1/saved", { pick_id }),
    unsave: (pick_id: string) =>
      request<void>("DELETE", `/v1/saved/${encodeURIComponent(pick_id)}`),
    async deleteAccount(): Promise<void> {
      await request<void>("DELETE", "/v1/account");
      tokens.clear();
    },
  };
}

export type WaxClient = ReturnType<typeof createClient>;

export const api = createClient();
