import type { Pick, Verdict } from "../api/types";
import { Cover } from "./Cover";

export const TIER_LABEL: Record<string, string> = {
  established: "Well known",
  mid: "Under the radar",
  deep_cut: "Deep cut",
};

const VERDICTS: { value: Verdict; label: string }[] = [
  { value: "love", label: "Love it" },
  { value: "known", label: "Know it" },
  { value: "dislike", label: "Not for me" },
];

export function listJoin(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

interface Props {
  pick: Pick;
  verdict: Verdict | null;
  saved: boolean;
  savePending: boolean;
  note: string | null;
  onVerdict: (v: Verdict) => void;
  onToggleSave: () => void;
}

export function PickCard({ pick, verdict, saved, savePending, note, onVerdict, onToggleSave }: Props) {
  const tier = TIER_LABEL[pick.tier];
  const headingId = `pick-${pick.id}`;
  return (
    <article aria-labelledby={headingId} className="overflow-hidden rounded-[1.25rem] bg-card shadow-[0_1px_0_rgb(var(--line)),0_18px_40px_-28px_rgb(0_0_0/0.45)]">
      <div className="relative">
        <Cover url={pick.cover_url} artist={pick.artist_name} album={pick.start_with} size="large" />
        {tier ? (
          <span className="absolute bottom-3 left-3 flex h-[5rem] w-[5rem] -rotate-[8deg] items-center justify-center rounded-full border-2 border-sticker-ink/70 bg-sticker p-2 text-center text-[0.8125rem] font-bold leading-[1.1] text-sticker-ink shadow-[0_2px_6px_rgb(0_0_0/0.3)]">
            {tier}
          </span>
        ) : null}
      </div>

      <div className="px-5 pb-5 pt-4">
        <div className="flex items-start gap-3">
          <h2 id={headingId} className="min-w-0 flex-1 pt-1 font-serif text-[1.75rem] font-semibold leading-[1.15] tracking-[-0.01em] [overflow-wrap:anywhere]">
            {pick.artist_name}
          </h2>
          <button
            type="button"
            aria-pressed={saved}
            aria-label={saved ? `Saved: ${pick.artist_name}. Tap to remove from saved` : `Save ${pick.artist_name}`}
            disabled={savePending}
            onClick={onToggleSave}
            className={`-mr-2 flex h-14 w-14 shrink-0 flex-col items-center justify-center gap-0.5 rounded-xl text-[0.75rem] font-semibold ${saved ? "text-stock" : "text-muted"}`}
          >
            <svg width="18" height="22" viewBox="0 0 14 17" aria-hidden="true">
              <path d="M2 1.5h10v14L7 12l-5 3.5z" fill={saved ? "currentColor" : "none"} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
            </svg>
            <span aria-hidden="true">{saved ? "Saved" : "Save"}</span>
          </button>
        </div>
        {pick.headline ? <p className="mt-1.5 text-[1.0625rem] font-semibold leading-snug">{pick.headline}</p> : null}
        {pick.reason ? <p className="mt-2 font-serif text-[1.0625rem] leading-[1.55] text-ink/90">{pick.reason}</p> : null}

        {pick.start_with || pick.similar_to.length ? (
          <dl className="mt-4 space-y-1.5 border-t border-line pt-3.5 text-[0.9375rem] leading-snug">
            {pick.start_with ? (
              <div>
                <dt className="inline text-muted">Start with: </dt>
                <dd className="inline font-semibold">{pick.start_with}</dd>
              </div>
            ) : null}
            {pick.similar_to.length ? (
              <div>
                <dt className="inline text-muted">Because you love </dt>
                <dd className="inline">{listJoin(pick.similar_to)}</dd>
              </div>
            ) : null}
          </dl>
        ) : null}

        <div className={`mt-4 grid gap-2 ${pick.links.spotify ? "grid-cols-3" : "grid-cols-2"}`}>
          <ListenLinks pick={pick} />
        </div>

        <div role="group" aria-label={`Your verdict on ${pick.artist_name}`} className="mt-3 grid grid-cols-3 gap-1 rounded-full bg-paper p-1">
          {VERDICTS.map((v) => {
            const on = verdict === v.value;
            return (
              <button
                key={v.value}
                type="button"
                aria-pressed={on}
                onClick={() => onVerdict(v.value)}
                className={`min-h-[44px] rounded-full px-1 text-[0.875rem] font-semibold transition-colors ${
                  on ? "bg-stock text-stock-ink" : "text-ink"
                }`}
              >
                {on ? (
                  <svg width="12" height="12" viewBox="0 0 12 12" className="-mt-0.5 mr-1 inline" aria-hidden="true">
                    <path d="M2 6.5l2.5 2.5L10 3.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                ) : null}
                {v.label}
              </button>
            );
          })}
        </div>
        {note ? (
          <p role="status" className="mt-2 text-sm text-alert">
            {note}
          </p>
        ) : null}
      </div>
    </article>
  );
}

export function ListenLinks({ pick, compact = false }: { pick: Pick; compact?: boolean }) {
  const what = pick.start_with ? `${pick.start_with} by ${pick.artist_name}` : pick.artist_name;
  const cls = compact ? "link-out text-sm" : "btn border border-line px-1.5 text-[0.8125rem] whitespace-nowrap";
  return (
    <>
      <a className={cls} href={pick.links.apple_music} target="_blank" rel="noopener noreferrer" aria-label={`Find ${what} on Apple Music (opens in a new tab)`}>
        Apple Music
        <ExternalIcon />
      </a>
      {pick.links.spotify ? (
        <a className={cls} href={pick.links.spotify} target="_blank" rel="noopener noreferrer" aria-label={`Find ${what} on Spotify (opens in a new tab)`}>
          Spotify
          <ExternalIcon />
        </a>
      ) : null}
      <a className={cls} href={pick.links.bandcamp} target="_blank" rel="noopener noreferrer" aria-label={`Find ${what} on Bandcamp (opens in a new tab)`}>
        Bandcamp
        <ExternalIcon />
      </a>
    </>
  );
}

function ExternalIcon() {
  return (
    <svg width="11" height="11" viewBox="0 0 11 11" aria-hidden="true" className="opacity-60">
      <path d="M4 1.5h5.5V7M9.5 1.5L1.5 9.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}
