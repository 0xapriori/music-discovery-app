import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { Mix, ProfileSummary } from "../api/types";
import { ArtistChips } from "../components/ArtistChips";
import { MixChoice } from "../components/MixChoice";
import { WaxMark } from "../components/WaxMark";
import { MAX_ARTISTS, MIN_ARTISTS } from "../lib/artists";
import { errorMessage, minutesFrom } from "../lib/messages";

function registerMessage(e: unknown): string {
  if (e instanceof ApiError && e.kind === "http") {
    if (e.status === 403) return "Wax isn't taking new sign-ups right now. Check back soon.";
    if (e.status === 429) return `Too many sign-ups from this connection just now. Try again in ${minutesFrom(e.retryAfter)}.`;
  }
  return errorMessage(e, "setting you up");
}

export function Welcome({ onDone }: { onDone: (p: ProfileSummary) => void }) {
  const [artists, setArtists] = useState<string[]>([]);
  const [mix, setMix] = useState<Mix>("balanced");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const missing = Math.max(0, MIN_ARTISTS - artists.length);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (missing || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (!api.hasToken()) {
        try {
          await api.register();
        } catch (err) {
          setError(registerMessage(err));
          return;
        }
      }
      const profile = await api.onboard(artists, mix);
      onDone(profile);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return; // App returns to a fresh welcome
      setError(errorMessage(err, "saving your artists"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main
      className="safe-x mx-auto min-h-full max-w-column pb-10"
      style={{ paddingTop: "calc(var(--safe-top) + 2.5rem)", paddingBottom: "calc(var(--safe-bottom) + 2.5rem)" }}
    >
      <header className="flex items-center gap-3">
        <WaxMark size={44} className="text-ink" />
        <h1 className="font-serif text-[2.5rem] font-semibold leading-none tracking-[-0.02em]">Wax</h1>
      </header>
      <p className="mt-6 max-w-[22rem] font-serif text-[1.375rem] leading-[1.35]">
        Tell us what you love. Each day you get a few artists to try next, and the reason each one is for you.
      </p>

      <form onSubmit={submit} className="mt-9 space-y-7" noValidate>
        <ArtistChips
          artists={artists}
          onChange={setArtists}
          max={MAX_ARTISTS}
          label="Name a few artists you love"
          hint={`At least ${MIN_ARTISTS}, up to ${MAX_ARTISTS}. Press return or type a comma after each name.`}
          placeholder="Artist name"
          disabled={busy}
        />

        <MixChoice name="welcome-mix" legend="How far off the beaten track?" value={mix} onChange={setMix} disabled={busy} />

        <div>
          <button type="submit" className="btn-primary w-full text-base" disabled={busy || missing > 0} aria-describedby="welcome-status">
            {busy ? "Setting up…" : "Show me what to play"}
          </button>
          <p id="welcome-status" className="mt-3 min-h-[1.25rem] text-center text-sm text-muted" aria-live="polite">
            {missing > 0 ? (missing === MIN_ARTISTS ? `Add ${MIN_ARTISTS} artists to start.` : `Add ${missing} more to start.`) : null}
          </p>
          {error ? (
            <p role="alert" className="mt-1 text-center text-[0.9375rem] font-medium text-alert">
              {error}
            </p>
          ) : null}
        </div>
      </form>
    </main>
  );
}
