import { ApiError } from "../api/client";

export function minutesFrom(seconds: number | null): string {
  if (seconds == null) return "a little while";
  const m = Math.max(1, Math.ceil(seconds / 60));
  return m === 1 ? "a minute" : `${m} minutes`;
}

export const OFFLINE = "Couldn't reach Wax. Check your connection and try again.";

/** A plain sentence for an error from the API, for the action named in `doing`. */
export function errorMessage(e: unknown, doing: string): string {
  if (!(e instanceof ApiError)) return `Something went wrong while ${doing}. Try again.`;
  if (e.kind === "network") return OFFLINE;
  if (e.kind === "bad-response") return `Wax gave an answer it couldn't read while ${doing}. Try again in a moment.`;
  if (e.status === 429) return `Too many tries just now. Try again in ${minutesFrom(e.retryAfter)}.`;
  if (e.status >= 500) return `Wax had a problem while ${doing}. Try again in a moment.`;
  return `Couldn't finish ${doing}. Try again.`;
}
