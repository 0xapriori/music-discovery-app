import { useState } from "react";
import type { SavedPick } from "../api/types";
import { Cover } from "../components/Cover";
import { Notice } from "../components/Notice";
import { ListenLinks } from "../components/PickCard";

interface Props {
  active: boolean;
  saved: SavedPick[] | null;
  error: string | null;
  onRetry: () => void;
  onRemove: (pickId: string) => Promise<string | null>;
  onGoToday: () => void;
}

export function Saved({ active, saved, error, onRetry, onRemove, onGoToday }: Props) {
  const [notes, setNotes] = useState<Record<string, string | null>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const list = saved ? [...saved].reverse() : null; // newest first

  async function remove(id: string) {
    setBusy((b) => ({ ...b, [id]: true }));
    const err = await onRemove(id);
    setBusy((b) => ({ ...b, [id]: false }));
    setNotes((n) => ({ ...n, [id]: err }));
  }

  return (
    <main hidden={!active} className="safe-x tab-clearance mx-auto max-w-column" style={{ paddingTop: "calc(var(--safe-top) + 1.75rem)" }}>
      <h1 className="font-serif text-[2.25rem] font-semibold leading-[1.05] tracking-[-0.02em]">Saved</h1>
      <p className="mt-1.5 text-[0.9375rem] text-muted">
        {list && list.length ? `${list.length} ${list.length === 1 ? "record" : "records"} to look for` : "Records to look for, in one place."}
      </p>

      <div className="mt-6">
        {error ? (
          <Notice tone="error" title="Couldn't load your saved picks" action={<button className="btn-primary" onClick={onRetry}>Try again</button>}>
            {error}
          </Notice>
        ) : list === null ? (
          <p role="status" className="text-muted">
            Loading…
          </p>
        ) : list.length === 0 ? (
          <Notice title="Nothing saved yet" action={<button className="btn-primary" onClick={onGoToday}>Go to today's picks</button>}>
            Tap Save on any pick and it stays here, with links to listen or buy.
          </Notice>
        ) : (
          <ul className="divide-y divide-line overflow-hidden rounded-[1.25rem] bg-card">
            {list.map((p) => (
              <li key={p.id} className="flex gap-4 p-4">
                <Cover url={p.cover_url} artist={p.artist_name} album={p.start_with} size="small" className="h-[4.5rem] w-[4.5rem] shrink-0 rounded-md" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-start justify-between gap-2">
                    <h2 className="pt-0.5 font-serif text-[1.25rem] font-semibold leading-tight [overflow-wrap:anywhere]">{p.artist_name}</h2>
                    <button
                      type="button"
                      onClick={() => remove(p.id)}
                      disabled={!!busy[p.id]}
                      className="-mr-2 -mt-2.5 flex h-11 min-w-[44px] shrink-0 items-center justify-center rounded-full px-2 text-sm font-semibold text-muted"
                      aria-label={`Remove ${p.artist_name} from saved`}
                    >
                      Remove
                    </button>
                  </div>
                  {p.start_with ? (
                    <p className="mt-0.5 text-[0.9375rem] leading-snug">
                      <span className="text-muted">Start with: </span>
                      <span className="font-semibold">{p.start_with}</span>
                    </p>
                  ) : null}
                  <div className="-mb-2 mt-0.5 flex flex-wrap gap-x-4">
                    <ListenLinks pick={p} compact />
                  </div>
                  {notes[p.id] ? (
                    <p role="status" className="mt-1 text-sm text-alert">
                      {notes[p.id]}
                    </p>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </main>
  );
}
