import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { Mix, ProfileSummary, Verdict } from "../api/types";
import { ArtistChips } from "../components/ArtistChips";
import { MixChoice, mixLabel } from "../components/MixChoice";
import { artistKey, MAX_ARTISTS } from "../lib/artists";
import { errorMessage } from "../lib/messages";

interface Props {
  active: boolean;
  profile: ProfileSummary;
  onProfile: (p: ProfileSummary) => void;
  onDeleted: () => void;
}

const MOVE_TARGETS: { verdict: Verdict; label: string }[] = [
  { verdict: "love", label: "Move to Love" },
  { verdict: "known", label: "Move to Known" },
  { verdict: "dislike", label: "Not for me" },
];

function ArtistList({
  title,
  category,
  names,
  empty,
  busyKey,
  selected,
  onSelect,
  onMove,
  onRemove,
}: {
  title: string;
  category: Verdict;
  names: string[];
  empty: string;
  busyKey: string | null;
  selected: string | null;
  onSelect: (name: string | null) => void;
  onMove: (name: string, target: Verdict) => void;
  onRemove: (name: string) => void;
}) {
  const selectedInSection = selected && names.some((n) => artistKey(n) === artistKey(selected)) ? selected : null;
  return (
    <section className="py-5">
      <h2 className="flex items-baseline justify-between gap-3 text-[0.9375rem] font-semibold">
        {title}
        <span className="text-sm font-normal tabular-nums text-muted">{names.length}</span>
      </h2>
      {names.length ? (
        <>
          <ul className="mt-3 flex flex-wrap gap-2">
            {names.map((n) => {
              const key = artistKey(n);
              const isSelected = selectedInSection !== null && artistKey(selectedInSection) === key;
              const isBusy = busyKey === key;
              return (
                <li
                  key={n}
                  className={`inline-flex max-w-full items-center rounded-full border transition-colors ${
                    isSelected ? "border-stock bg-stock text-stock-ink" : "border-line bg-card/60 text-ink"
                  } ${isBusy ? "opacity-50" : ""}`}
                >
                  <button
                    type="button"
                    disabled={isBusy}
                    aria-expanded={isSelected}
                    onClick={() => onSelect(isSelected ? null : n)}
                    className="min-h-[38px] truncate pl-3.5 pr-1 font-serif text-[1rem] leading-snug"
                  >
                    {n}
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onRemove(n)}
                    aria-label={`Remove ${n} from ${title}`}
                    className={`flex h-[38px] w-[34px] shrink-0 items-center justify-center rounded-r-full ${
                      isSelected ? "text-stock-ink/85" : "text-muted hover:text-ink"
                    }`}
                  >
                    <svg width="10" height="10" viewBox="0 0 12 12" aria-hidden="true">
                      <path d="M2 2l8 8M10 2l-8 8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
                    </svg>
                  </button>
                </li>
              );
            })}
          </ul>
          {selectedInSection ? (
            <div className="wax-in mt-3 rounded-2xl border border-line bg-card p-3">
              <p className="text-sm font-medium text-muted">
                Update <span className="font-semibold text-ink">{selectedInSection}</span>
              </p>
              <div className="mt-2.5 flex flex-wrap gap-2">
                {MOVE_TARGETS.filter((t) => t.verdict !== category).map((t) => (
                  <button
                    key={t.verdict}
                    type="button"
                    disabled={busyKey === artistKey(selectedInSection)}
                    onClick={() => onMove(selectedInSection, t.verdict)}
                    className="btn-quiet min-h-[40px] px-3.5 text-sm"
                  >
                    {t.label}
                  </button>
                ))}
                <button
                  type="button"
                  disabled={busyKey === artistKey(selectedInSection)}
                  onClick={() => onRemove(selectedInSection)}
                  className="btn min-h-[40px] border border-alert/50 px-3.5 text-sm text-alert"
                >
                  Remove
                </button>
              </div>
            </div>
          ) : null}
        </>
      ) : (
        <p className="mt-2 text-[0.9375rem] text-muted">{empty}</p>
      )}
    </section>
  );
}

export function You({ active, profile, onProfile, onDeleted }: Props) {
  const [selectedArtist, setSelectedArtist] = useState<string | null>(null);
  const [artistBusyKey, setArtistBusyKey] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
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

  async function removeArtist(name: string) {
    const key = artistKey(name);
    setArtistBusyKey(key);
    setListError(null);
    try {
      const updated = await api.removeArtist(name);
      onProfile(updated);
      if (selectedArtist && artistKey(selectedArtist) === key) setSelectedArtist(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setListError(errorMessage(err, `removing ${name}`));
    } finally {
      setArtistBusyKey(null);
    }
  }

  async function moveArtist(name: string, target: Verdict) {
    const key = artistKey(name);
    setArtistBusyKey(key);
    setListError(null);
    try {
      await api.feedback(name, target);
      const updated = await api.profile();
      onProfile(updated);
      setSelectedArtist(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      setListError(errorMessage(err, `updating ${name}`));
    } finally {
      setArtistBusyKey(null);
    }
  }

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
      <p className="mt-1.5 text-[0.9375rem] text-muted">
        Every verdict lands here and shapes both Chat and Today. Tap any artist to move or remove them.
      </p>
      {listError ? (
        <p role="alert" className="mt-3 rounded-xl bg-card px-4 py-3 text-[0.9375rem] text-alert">
          {listError}
        </p>
      ) : null}

      <div className="mt-4 divide-y divide-line">
        <ArtistList
          title="Artists you love"
          category="love"
          names={profile.liked_artists}
          empty="None yet."
          busyKey={artistBusyKey}
          selected={selectedArtist}
          onSelect={setSelectedArtist}
          onMove={moveArtist}
          onRemove={removeArtist}
        />
        <ArtistList
          title="Artists you already know"
          category="known"
          names={profile.known_artists}
          empty="Tap Know it on a pick you've heard before, or import a playlist."
          busyKey={artistBusyKey}
          selected={selectedArtist}
          onSelect={setSelectedArtist}
          onMove={moveArtist}
          onRemove={removeArtist}
        />
        <ArtistList
          title="Not for you"
          category="dislike"
          names={profile.disliked_artists}
          empty="Tap Not for me on a pick and Wax won't suggest them again."
          busyKey={artistBusyKey}
          selected={selectedArtist}
          onSelect={setSelectedArtist}
          onMove={moveArtist}
          onRemove={removeArtist}
        />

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
