import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { Mix, ProfileSummary } from "../api/types";
import { ArtistChips } from "../components/ArtistChips";
import { MixChoice, mixLabel } from "../components/MixChoice";
import { MAX_ARTISTS } from "../lib/artists";
import { errorMessage } from "../lib/messages";

interface Props {
  active: boolean;
  profile: ProfileSummary;
  onProfile: (p: ProfileSummary) => void;
  onDeleted: () => void;
}

function ArtistList({ title, names, empty }: { title: string; names: string[]; empty: string }) {
  return (
    <section className="py-5">
      <h2 className="flex items-baseline justify-between gap-3 text-[0.9375rem] font-semibold">
        {title}
        <span className="text-sm font-normal tabular-nums text-muted">{names.length}</span>
      </h2>
      {names.length ? (
        <ul className="mt-3 flex flex-wrap gap-2">
          {names.map((n) => (
            <li key={n} className="rounded-full border border-line px-3 py-1 font-serif text-[1rem] leading-snug">
              {n}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-[0.9375rem] text-muted">{empty}</p>
      )}
    </section>
  );
}

export function You({ active, profile, onProfile, onDeleted }: Props) {
  const [playlistUrl, setPlaylistUrl] = useState("");
  const [plBusy, setPlBusy] = useState(false);
  const [plMsg, setPlMsg] = useState<{ text: string; error: boolean } | null>(null);
  const [adding, setAdding] = useState<string[]>([]);
  const [addBusy, setAddBusy] = useState(false);
  const [addMsg, setAddMsg] = useState<{ text: string; error: boolean } | null>(null);
  const [mixBusy, setMixBusy] = useState(false);
  const [mixMsg, setMixMsg] = useState<{ text: string; error: boolean } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [delBusy, setDelBusy] = useState(false);
  const [delError, setDelError] = useState<string | null>(null);

  async function importPlaylist(e: React.FormEvent) {
    e.preventDefault();
    const url = playlistUrl.trim();
    if (!url || plBusy) return;
    setPlBusy(true);
    setPlMsg(null);
    try {
      const res = await api.importPlaylist(url, { build_picks: false });
      onProfile(res.profile);
      const title = res.playlist_name ? ` from ${res.playlist_name}` : "";
      setPlMsg({
        text:
          res.added_count > 0
            ? `Imported ${res.added_count} new ${res.added_count === 1 ? "artist" : "artists"}${title}.`
            : `Found ${res.imported_count} artists${title} — all already in your profile.`,
        error: false,
      });
      setPlaylistUrl("");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setPlMsg({ text: errorMessage(err, "importing that playlist"), error: true });
    } finally {
      setPlBusy(false);
    }
  }

  async function addArtists() {
    if (!adding.length) return;
    setAddBusy(true);
    setAddMsg(null);
    try {
      const p = await api.addArtists(adding);
      onProfile(p);
      setAddMsg({ text: `Added ${adding.length === 1 ? adding[0] : `${adding.length} artists`}. New picks will take ${adding.length === 1 ? "it" : "them"} into account.`, error: false });
      setAdding([]);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setAddMsg({ text: errorMessage(e, "adding those artists"), error: true });
    } finally {
      setAddBusy(false);
    }
  }

  async function changeMix(m: Mix) {
    const before = profile.mix_preference;
    onProfile({ ...profile, mix_preference: m });
    setMixBusy(true);
    setMixMsg(null);
    try {
      const p = await api.setMix(m);
      onProfile(p);
      setMixMsg({ text: `Mix set to ${mixLabel(m).toLowerCase()}. It applies from your next new picks.`, error: false });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      onProfile({ ...profile, mix_preference: before });
      setMixMsg({ text: errorMessage(e, "changing your mix"), error: true });
    } finally {
      setMixBusy(false);
    }
  }

  async function deleteAccount() {
    setDelBusy(true);
    setDelError(null);
    try {
      await api.deleteAccount();
      onDeleted();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setDelError(errorMessage(e, "deleting your account"));
      setDelBusy(false);
    }
  }

  return (
    <main hidden={!active} className="safe-x tab-clearance mx-auto max-w-column" style={{ paddingTop: "calc(var(--safe-top) + 1.75rem)" }}>
      <h1 className="font-serif text-[2.25rem] font-semibold leading-[1.05] tracking-[-0.02em]">Your taste</h1>
      <p className="mt-1.5 text-[0.9375rem] text-muted">Every verdict you give on a pick lands here and shapes the next ones.</p>

      <div className="mt-4 divide-y divide-line">
        <ArtistList title="Artists you love" names={profile.liked_artists} empty="None yet." />
        <ArtistList title="Artists you already know" names={profile.known_artists} empty="Tap Know it on a pick you've heard before." />
        <ArtistList title="Not for you" names={profile.disliked_artists} empty="Tap Not for me on a pick and Wax won't suggest them again." />

        <section className="py-6">
          <form onSubmit={importPlaylist} noValidate>
            <label htmlFor="you-playlist" className="block text-[0.9375rem] font-semibold">
              Import a playlist
            </label>
            <p className="mt-1 text-sm text-muted">Paste a public Spotify, Apple Music, or Bandcamp link.</p>
            <div className="mt-3 flex gap-2">
              <input
                id="you-playlist"
                type="url"
                inputMode="url"
                autoComplete="off"
                spellCheck={false}
                disabled={plBusy}
                value={playlistUrl}
                onChange={(e) => setPlaylistUrl(e.target.value)}
                placeholder="https://open.spotify.com/playlist/…"
                className="min-h-[44px] min-w-0 flex-1 rounded-2xl border border-line bg-card px-3.5 text-base text-ink placeholder:text-muted focus:border-stock focus:outline-none disabled:opacity-60"
              />
              <button type="submit" className="btn-primary shrink-0 px-4" disabled={plBusy || !playlistUrl.trim()}>
                {plBusy ? "Importing…" : "Import"}
              </button>
            </div>
            {plMsg ? (
              <p role={plMsg.error ? "alert" : "status"} className={`mt-3 text-[0.9375rem] ${plMsg.error ? "text-alert" : "text-muted"}`}>
                {plMsg.text}
              </p>
            ) : null}
          </form>
        </section>

        <section className="py-6">
          <ArtistChips
            artists={adding}
            onChange={setAdding}
            max={MAX_ARTISTS}
            label="Add more artists you love"
            hint="Up to 15 at a time. Press return or type a comma after each name."
            placeholder="Artist name"
            disabled={addBusy}
          />
          <button type="button" className="btn-primary" disabled={!adding.length || addBusy} onClick={addArtists}>
            {addBusy ? "Adding…" : adding.length > 1 ? `Add ${adding.length} artists` : "Add artist"}
          </button>
          {addMsg ? (
            <p role={addMsg.error ? "alert" : "status"} className={`mt-3 text-[0.9375rem] ${addMsg.error ? "text-alert" : "text-muted"}`}>
              {addMsg.text}
            </p>
          ) : null}
        </section>

        <section className="py-6">
          <MixChoice name="you-mix" legend="Your mix" value={profile.mix_preference} onChange={changeMix} disabled={mixBusy} />
          <p role={mixMsg?.error ? "alert" : "status"} className={`mt-3 min-h-[1.25rem] text-[0.9375rem] ${mixMsg?.error ? "text-alert" : "text-muted"}`}>
            {mixMsg?.text}
          </p>
        </section>

        <section className="py-6">
          <h2 className="text-[0.9375rem] font-semibold">Your account</h2>
          <p className="mt-1 text-[0.9375rem] leading-relaxed text-muted">
            Your account has no name or email. It lives in this browser, so clearing this site's data signs you out for good.
          </p>
          {!confirming ? (
            <button type="button" className="btn mt-4 border border-alert/50 text-alert" onClick={() => setConfirming(true)}>
              Delete my account and data
            </button>
          ) : (
            <div role="alertdialog" aria-labelledby="del-title" aria-describedby="del-desc" className="mt-4 rounded-2xl border border-alert/50 bg-card p-4">
              <h3 id="del-title" className="font-semibold">
                Delete everything?
              </h3>
              <p id="del-desc" className="mt-1 text-[0.9375rem] leading-relaxed text-muted">
                Your artists, verdicts, picks and saved list will be deleted. This can't be undone.
              </p>
              <div className="mt-4 flex flex-wrap gap-3">
                <button type="button" className="btn bg-alert text-card" onClick={deleteAccount} disabled={delBusy}>
                  {delBusy ? "Deleting…" : "Delete everything"}
                </button>
                <button type="button" className="btn-quiet" onClick={() => setConfirming(false)} disabled={delBusy} autoFocus>
                  Keep my account
                </button>
              </div>
              {delError ? (
                <p role="alert" className="mt-3 text-[0.9375rem] text-alert">
                  {delError}
                </p>
              ) : null}
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
