import { describe, expect, it, vi } from "vitest";
import { ApiError, createClient, parseRetryAfter, type TokenStore } from "./client";

function memoryTokens(initial: string | null = null): TokenStore & { value: string | null } {
  const t = {
    value: initial,
    get: () => t.value,
    set: (v: string) => {
      t.value = v;
    },
    clear: () => {
      t.value = null;
    },
  };
  return t;
}

function respond(status: number, body?: unknown, headers: Record<string, string> = {}) {
  const text = body === undefined ? "" : typeof body === "string" ? body : JSON.stringify(body);
  return vi.fn(async () => new Response(status === 204 ? null : text, { status, headers }));
}

describe("api client", () => {
  it("sends the bearer token and JSON body", async () => {
    const fetch = respond(200, { onboarded: true });
    const api = createClient({ fetch, tokens: memoryTokens("tok") });
    await api.onboard(["Duster", "Slowdive", "Low"], "deep");
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/v1/onboarding");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(JSON.parse(init.body as string)).toEqual({ loved_artists: ["Duster", "Slowdive", "Low"], mix: "deep" });
  });

  it("does not send a token to register, and stores the one it gets", async () => {
    const fetch = respond(201, { token: "new", user_id: "u1" });
    const tokens = memoryTokens("old");
    const api = createClient({ fetch, tokens });
    await api.register();
    const [, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
    expect(init.body).toBeUndefined();
    expect(tokens.value).toBe("new");
  });

  it("clears the token and calls onUnauthorized on 401", async () => {
    const tokens = memoryTokens("tok");
    const onUnauthorized = vi.fn();
    const api = createClient({ fetch: respond(401, { detail: "Invalid token" }), tokens, onUnauthorized });
    await expect(api.profile()).rejects.toMatchObject({ kind: "http", status: 401, detail: "Invalid token" });
    expect(tokens.value).toBeNull();
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });

  it("reads Retry-After on 429", async () => {
    const api = createClient({ fetch: respond(429, { detail: "Too many" }, { "Retry-After": "1200" }), tokens: memoryTokens("t") });
    const err = await api.picks({ refresh: true }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(429);
    expect(err.retryAfter).toBe(1200);
  });

  it("turns a fetch rejection into a network error", async () => {
    const api = createClient({ fetch: vi.fn(async () => Promise.reject(new TypeError("Load failed"))), tokens: memoryTokens("t") });
    await expect(api.picks()).rejects.toMatchObject({ kind: "network", status: 0 });
  });

  it("treats a 2xx HTML page (SPA fallback) as a bad response", async () => {
    const api = createClient({ fetch: respond(200, "<!DOCTYPE html><html></html>"), tokens: memoryTokens("t") });
    await expect(api.picksStatus()).rejects.toMatchObject({ kind: "bad-response" });
  });

  it("keeps a non-JSON error body as an http error without detail", async () => {
    const api = createClient({ fetch: respond(502, "Bad Gateway"), tokens: memoryTokens("t") });
    await expect(api.saved()).rejects.toMatchObject({ kind: "http", status: 502, detail: null });
  });

  it("joins FastAPI validation messages into detail", async () => {
    const api = createClient({
      fetch: respond(422, { detail: [{ msg: "List should have at least 1 item" }, { msg: "Field required" }] }),
      tokens: memoryTokens("t"),
    });
    await expect(api.onboard([])).rejects.toMatchObject({ status: 422, detail: "List should have at least 1 item; Field required" });
  });

  it("returns undefined on 204 and encodes the pick id", async () => {
    const fetch = respond(204);
    const api = createClient({ fetch, tokens: memoryTokens("t") });
    await expect(api.unsave("a b/c")).resolves.toBeUndefined();
    expect(fetch.mock.calls[0][0 as never]).toBe("/v1/saved/a%20b%2Fc");
  });

  it("clears the token after deleting the account", async () => {
    const tokens = memoryTokens("t");
    const api = createClient({ fetch: respond(204), tokens });
    await api.deleteAccount();
    expect(tokens.value).toBeNull();
  });
});

describe("parseRetryAfter", () => {
  it("parses seconds and HTTP dates", () => {
    expect(parseRetryAfter("30")).toBe(30);
    expect(parseRetryAfter(null)).toBeNull();
    expect(parseRetryAfter("soon")).toBeNull();
    const now = Date.parse("2026-12-06T12:00:00Z");
    expect(parseRetryAfter("Sun, 06 Dec 2026 12:02:00 GMT", now)).toBe(120);
  });
});
