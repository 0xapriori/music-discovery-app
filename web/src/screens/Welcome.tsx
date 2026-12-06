import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { Mix, ProfileSummary } from "../api/types";
import { ArtistChips } from "../components/ArtistChips";
import { MixChoice } from "../components/MixChoice";
import { WaxMark } from "../components/WaxMark";
import { isPlaylistUrl, MAX_ARTISTS, MIN_ARTISTS } from "../lib/artists";
import { errorMessage, minutesFrom } from "../lib/messages";

function registerMessage(e: unknown): string {
  if (e instanceof ApiError && e.kind === "http") {
    if (e.status === 403) return "Wax isn't taking new sign-ups right now. Check back soon.";
    if (e.status === 429) return `Too many sign-ups from this connection just now. Try again in ${minutesFrom(e.retryAfter)}.`;
  }
  return errorMessage(e, "setting you up");
}

interface Props {
  onDone: (p: ProfileSummary, openTab?: "chat" | "today") => void;
}

export function Welcome({ onDone }: Props) {
  const [playlistUrl, setPlaylistUrl] = useState("");
  const [artists, setArtists] = useState<string[]>([]);
  const [mix, setMix] = useState<Mix>("balanced");
  const [busy, setBusy] = useState<"artists" | "playlist" | "chat" | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function ensureRegistered(): Promise<boolean> {
    if (api.hasToken()) return true;
    try {
      await api.register();
      return true;
    } catch (err) {
      setError(registerMessage(err));
      return false;
    }
  }

  async function submitArtists(e: React.FormEvent) {
    e.preventDefault();
    if (artists.length < MIN_ARTISTS || busy) return;
    setBusy("artists");
    setError(null);
    try {
      if (!(await ensureRegistered())) return;
      // If the user accidentally pasted a playlist URL into the artist box, handle it gracefully
      if (artists.length === 1 && isPlaylistUrl(artists[0])) {
        const res = await api.importPlaylist(artists[0], { mix, build_picks: true });
        onDone(res.profile, "chat");
        return;
      }
      const profile = await api.onboard(artists, mix);
      onDone(profile, "chat");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setError(errorMessage(err, "saving your artists"));
    } finally {
      setBusy(null);
    }
  }

  async function submitPlaylist(e: React.FormEvent) {
    e.preventDefault();
    const url = playlistUrl.trim();
    if (!url || busy) return;
    setBusy("playlist");
    setError(null);
    try {
      if (!(await ensureRegistered())) return;
      const res = await api.importPlaylist(url, { mix, build_picks: true });
      onDone(res.profile, "chat");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setError(errorMessage(err, "importing that playlist"));
    } finally {
      setBusy(null);
    }
  }

  async function skipToChat() {
    if (busy) return;
    setBusy("chat");
    setError(null);
    try {
      if (!(await ensureRegistered())) return;
      const profile = await api.profile();
      onDone(profile, "chat");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setError(errorMessage(err, "opening chat"));
    } finally {
      setBusy(null);
    }
  }

  return (
    <main
      className="safe-x mx-auto min-h-full max-w-column pb-10"
      style={{ paddingTop: "calc(var(--safe-top) + 2.25rem)", paddingBottom: "calc(var(--safe-bottom) + 2.5rem)" }}
    >
      <header className="flex items-center gap-3">
        <WaxMark size={44} className="text-ink" />
        <h1 className="font-serif text-[2.5rem] font-semibold leading-none tracking-[-0.02em]">Wax</h1>
      </header>
      <p className="mt-5 max-w-[23rem] font-serif text-[1.375rem] leading-[1.35]">
        Paste a playlist, name even one artist you love, or just start chatting.
      </p>

      <form onSubmit={submitPlaylist} className="mt-8 space-y-3" noValidate>
        <label htmlFor="welcome-playlist" className="block text-[0.9375rem] font-semibold">
          Import a playlist or collection
        </label>
        <p className="text-sm text-muted">Spotify playlist, Apple Music playlist, or Bandcamp profile URL.</p>
        <div className="flex gap-2">
          <input
            id="welcome-playlist"
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            disabled={!!busy}
            value={playlistUrl}
            onChange={(e) => setPlaylistUrl(e.target.value)}
            placeholder="https://open.spotify.com/playlist/…"
            className="min-h-[44px] min-w-0 flex-1 rounded-2xl border border-line bg-card px-3.5 text-base text-ink placeholder:text-muted focus:border-stock focus:outline-none disabled:opacity-60"
          />
          <button type="submit" className="btn-primary shrink-0 px-4" disabled={!!busy || !playlistUrl.trim()}>
            {busy === "playlist" ? "Importing…" : "Import"}
          </button>
        </div>
      </form>

      <div className="my-7 flex items-center gap-3 text-sm text-muted">
        <span className="h-px flex-1 bg-line" />
        <span>or</span>
        <span className="h-px flex-1 bg-line" />
      </div>

      <form onSubmit={submitArtists} className="space-y-6" noValidate>
        <ArtistChips
          artists={artists}
          onChange={setArtists}
          max={MAX_ARTISTS}
          label="Name one or more artists you love"
          hint={`Even 1 artist is enough (up to ${MAX_ARTISTS}). Press return or comma after each name.`}
          placeholder="Artist name"
          disabled={!!busy}
        />

        <MixChoice name="welcome-mix" legend="How far off the beaten track?" value={mix} onChange={setMix} disabled={!!busy} />

        <div className="space-y-3">
          <button type="submit" className="btn-primary w-full text-base" disabled={!!busy || artists.length < MIN_ARTISTS}>
            {busy === "artists" ? "Setting up…" : "Start digging"}
          </button>
          <button type="button" className="btn-quiet w-full text-base" disabled={!!busy} onClick={skipToChat}>
            {busy === "chat" ? "Opening chat…" : "Skip & just chat with Wax"}
          </button>
        </div>

        {error ? (
          <p role="alert" className="rounded-xl bg-card px-4 py-3 text-[0.9375rem] text-alert">
            {error}
          </p>
        ) : null}
      </form>
    </main>
  );
}
