import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { Pick, PicksResponse, Verdict } from "../api/types";
import { mixLabel } from "../components/MixChoice";
import { Notice } from "../components/Notice";
import { PickCard } from "../components/PickCard";
import { WaxMark } from "../components/WaxMark";
import { errorMessage, minutesFrom, OFFLINE } from "../lib/messages";

const POLL_MS = 2000;
const SHOW_WAIT_AFTER_MS = 700;

type View =
  | { kind: "loading" }
  | { kind: "waiting"; fresh: boolean; since: number }
  | { kind: "ready" }
  | { kind: "error"; title: string; message: string };

interface Props {
  active: boolean;
  onboarded: boolean;
  verdictFor: (artist: string) => Verdict | null;
  isSaved: (pickId: string) => boolean;
  onVerdict: (pick: Pick, v: Verdict) => Promise<string | null>;
  onToggleSave: (pick: Pick) => Promise<string | null>;
  onNeedOnboarding: () => void;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function pickErrorView(e: unknown): View {
  if (e instanceof ApiError) {
    if (e.kind === "network") return { kind: "error", title: "You seem to be offline", message: OFFLINE };
    if (e.status === 504)
      return { kind: "error", title: "That took too long", message: "Finding your picks ran out of time. It usually works on a second try." };
    if (e.status === 429)
      return { kind: "error", title: "Slow down a little", message: `You've asked for a lot of picks this hour. Try again in ${minutesFrom(e.retryAfter)}.` };
  }
  return { kind: "error", title: "No picks this time", message: errorMessage(e, "finding your picks") };
}

function dayName(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "Today";
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return "Today";
  return d.toLocaleDateString(undefined, { weekday: "long" });
}

export function Today({ active, onboarded, verdictFor, isSaved, onVerdict, onToggleSave, onNeedOnboarding }: Props) {
  const [view, setView] = useState<View>({ kind: "loading" });
  const [slate, setSlate] = useState<PicksResponse | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string | null>>({});
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const run = useRef(0);
  const topRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    const my = ++run.current;
    const alive = () => run.current === my;
    setView({ kind: "loading" });
    setBanner(null);

    // 1. Is a slate already being built (another tab, or a request lost when the phone slept)?
    let state: string | null = null;
    try {
      state = (await api.picksStatus()).state;
    } catch (e) {
      if (!alive()) return;
      if (e instanceof ApiError && e.status === 401) return;
      if (e instanceof ApiError && e.kind === "network") return setView(pickErrorView(e));
      state = null; // status unavailable: go straight to picks
    }
    if (!alive()) return;

    if (state === "building") {
      setView({ kind: "waiting", fresh: true, since: Date.now() });
      while (alive()) {
        await sleep(POLL_MS);
        if (!alive()) return;
        try {
          const s = await api.picksStatus();
          if (s.state !== "building") break;
        } catch (e) {
          if (e instanceof ApiError && (e.status === 401 || e.kind === "network")) {
            if (alive() && e.kind === "network") setView(pickErrorView(e));
            return;
          }
          break;
        }
      }
      if (!alive()) return;
    }

    // 2. Ask for picks. A stored slate comes back at once; a new one takes a while.
    const fresh = state === "none" || state === "building";
    const waitTimer = setTimeout(() => {
      if (alive()) setView({ kind: "waiting", fresh: true, since: Date.now() });
    }, fresh ? 0 : SHOW_WAIT_AFTER_MS);
    try {
      const r = await api.picks();
      if (!alive()) return;
      setSlate(r);
      setView({ kind: "ready" });
    } catch (e) {
      if (!alive()) return;
      if (e instanceof ApiError && e.status === 409) return onNeedOnboarding();
      if (e instanceof ApiError && e.status === 401) return;
      setView(pickErrorView(e));
    } finally {
      clearTimeout(waitTimer);
    }
  }, [onNeedOnboarding]);

  useEffect(() => {
    if (!onboarded) return;
    load();
    return () => {
      run.current++;
    };
  }, [load, onboarded]);

  async function refresh() {
    if (refreshing) return;
    const my = ++run.current;
    setRefreshing(true);
    setBanner(null);
    setView({ kind: "waiting", fresh: false, since: Date.now() });
    topRef.current?.scrollIntoView({ block: "start" });
    try {
      const r = await api.picks({ refresh: true });
      if (run.current !== my) return;
      setSlate(r);
      setNotes({});
      setView({ kind: "ready" });
    } catch (e) {
      if (run.current !== my) return;
      if (e instanceof ApiError && e.status === 409) return onNeedOnboarding();
      if (e instanceof ApiError && e.status === 401) return;
      if (slate) {
        setView({ kind: "ready" });
        if (e instanceof ApiError && e.status === 429)
          setBanner(`That's the most new picks for this hour. You can ask again in ${minutesFrom(e.retryAfter)}.`);
        else if (e instanceof ApiError && e.status === 504) setBanner("New picks took too long this time. Your current picks are still here; try again in a moment.");
        else setBanner(errorMessage(e, "getting new picks"));
      } else {
        setView(pickErrorView(e));
      }
    } finally {
      if (run.current === my) setRefreshing(false);
    }
  }

  async function verdict(p: Pick, v: Verdict) {
    setNotes((n) => ({ ...n, [p.id]: null }));
    const err = await onVerdict(p, v);
    if (err) setNotes((n) => ({ ...n, [p.id]: err }));
  }

  async function toggleSave(p: Pick) {
    setPending((s) => ({ ...s, [p.id]: true }));
    setNotes((n) => ({ ...n, [p.id]: null }));
    const err = await onToggleSave(p);
    setPending((s) => ({ ...s, [p.id]: false }));
    if (err) setNotes((n) => ({ ...n, [p.id]: err }));
  }

  return (
    <main hidden={!active} className="safe-x tab-clearance mx-auto max-w-column" style={{ paddingTop: "calc(var(--safe-top) + 1rem)" }}>
      <div ref={topRef} className="flex min-h-[44px] items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <WaxMark size={26} className="text-ink" />
          <span className="font-serif text-[1.375rem] font-semibold tracking-[-0.01em]">Wax</span>
        </div>
        {view.kind === "ready" && slate ? (
          <button type="button" className="btn-quiet" onClick={refresh} disabled={refreshing}>
            <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 2.5v3h-3" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            New picks
          </button>
        ) : null}
      </div>

      {view.kind === "ready" && slate ? (
        <>
          <header className="mb-6 mt-5">
            <h1 className="font-serif text-[2.25rem] font-semibold leading-[1.05] tracking-[-0.02em]">
              {dayName(slate.generated_at) === "Today" ? "Today's picks" : `${dayName(slate.generated_at)}'s picks`}
            </h1>
            <p className="mt-1.5 text-[0.9375rem] text-muted">
              {slate.picks.length} {slate.picks.length === 1 ? "artist" : "artists"}, {mixLabel(slate.mix).toLowerCase()} mix
            </p>
            {banner ? (
              <p role="status" className="mt-3 rounded-xl bg-card px-4 py-3 text-[0.9375rem] leading-snug">
                {banner}
              </p>
            ) : null}
          </header>
          {slate.picks.length === 0 ? (
            <Notice
              title="Nothing new to show"
              action={
                <button className="btn-primary" onClick={refresh}>
                  Try new picks
                </button>
              }
            >
              Wax has run out of fresh artists for your current list. Add a few more artists you love under You, then ask for new picks.
            </Notice>
          ) : (
            <ol className="space-y-7" aria-label="Today's picks">
              {slate.picks.map((p) => (
                <li key={p.id}>
                  <PickCard
                    pick={p}
                    verdict={verdictFor(p.artist_name)}
                    saved={isSaved(p.id)}
                    savePending={!!pending[p.id]}
                    note={notes[p.id] ?? null}
                    onVerdict={(v) => verdict(p, v)}
                    onToggleSave={() => toggleSave(p)}
                  />
                </li>
              ))}
            </ol>
          )}
        </>
      ) : null}

      {!onboarded ? (
        <div className="mt-8">
          <Notice
            title="Your daily crate starts with one artist"
            action={
              <button type="button" className="btn-primary" onClick={onNeedOnboarding}>
                Go to Chat
              </button>
            }
          >
            Paste a playlist or name an artist in Chat (or under You), and Wax will build your daily picks here.
          </Notice>
        </div>
      ) : null}

      {onboarded && view.kind === "loading" ? (
        <p className="mt-16 text-center text-muted" role="status">
          Opening the shop…
        </p>
      ) : null}

      {onboarded && view.kind === "waiting" ? <Waiting fresh={view.fresh} since={view.since} /> : null}

      {onboarded && view.kind === "error" ? (
        <div className="mt-8">
          <Notice
            tone="error"
            title={view.title}
            action={
              <button type="button" className="btn-primary" onClick={load}>
                Try again
              </button>
            }
          >
            {view.message}
          </Notice>
        </div>
      ) : null}
    </main>
  );
}

function Waiting({ fresh, since }: { fresh: boolean; since: number }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const secs = Math.max(0, Math.round((now - since) / 1000));
  const slow = secs >= 45;
  return (
    <section className="mt-14 flex flex-col items-center text-center" role="status" aria-live="polite">
      <div className="relative">
        <WaxMark size={168} spinning className="text-ink" />
      </div>
      <h1 className="mt-8 font-serif text-[1.75rem] font-semibold leading-tight">
        {fresh ? "Digging through the crates…" : "Pulling a fresh stack…"}
      </h1>
      <p className="mt-2 max-w-[19rem] text-[0.9375rem] leading-relaxed text-muted">
        {slow
          ? "Still digging. Some days take longer; you can leave this screen open."
          : fresh
            ? "About half a minute the first time. After that, today's picks open straight away."
            : "This takes about half a minute."}
      </p>
      <p className="mt-4 text-sm tabular-nums text-muted" aria-hidden="true">
        {secs}s
      </p>
    </section>
  );
}
