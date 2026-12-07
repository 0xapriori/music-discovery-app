import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError } from "./api/client";
import type { Pick, ProfileSummary, SavedPick, Verdict } from "./api/types";
import { Notice } from "./components/Notice";
import { TabBar, type Tab } from "./components/TabBar";
import { WaxMark } from "./components/WaxMark";
import { artistKey } from "./lib/artists";
import { errorMessage } from "./lib/messages";
import { Chat } from "./screens/Chat";
import { Saved } from "./screens/Saved";
import { Today } from "./screens/Today";
import { Welcome } from "./screens/Welcome";
import { You } from "./screens/You";

type Phase = { kind: "starting" } | { kind: "welcome" } | { kind: "app" } | { kind: "start-error"; message: string };

const TABS: Tab[] = ["chat", "today", "saved", "you"];
const tabFromHash = (): Tab => {
  const h = window.location.hash.replace("#", "") as Tab;
  return TABS.includes(h) ? h : "chat";
};

function withVerdict(p: ProfileSummary, artist: string, v: Verdict | null): ProfileSummary {
  const key = artistKey(artist);
  const drop = (xs: string[]) => xs.filter((x) => artistKey(x) !== key);
  const liked = drop(p.liked_artists);
  const known = drop(p.known_artists);
  const disliked = drop(p.disliked_artists);
  if (v === "love") liked.push(artist);
  if (v === "known") known.push(artist);
  if (v === "dislike") disliked.push(artist);
  return {
    ...p,
    liked_artists: liked,
    known_artists: known,
    disliked_artists: disliked,
    counts: { ...p.counts, liked: liked.length, known: known.length, disliked: disliked.length },
  };
}

function verdictIn(p: ProfileSummary | null, artist: string): Verdict | null {
  if (!p) return null;
  const key = artistKey(artist);
  const has = (xs: string[]) => xs.some((x) => artistKey(x) === key);
  if (has(p.liked_artists)) return "love";
  if (has(p.known_artists)) return "known";
  if (has(p.disliked_artists)) return "dislike";
  return null;
}

export default function App() {
  const [phase, setPhase] = useState<Phase>({ kind: "starting" });
  const [profile, setProfile] = useState<ProfileSummary | null>(null);
  const [tab, setTabState] = useState<Tab>(tabFromHash);
  const [saved, setSaved] = useState<SavedPick[] | null>(null);
  const [savedError, setSavedError] = useState<string | null>(null);
  const [session, setSession] = useState(0); // bump to remount Today after onboarding

  const setTab = useCallback((t: Tab) => {
    setTabState(t);
    if (window.location.hash !== `#${t}`) history.replaceState(null, "", `#${t}`);
    window.scrollTo(0, 0);
  }, []);

  const reset = useCallback(() => {
    api.tokens.clear();
    setProfile(null);
    setSaved(null);
    setTabState("chat");
    history.replaceState(null, "", window.location.pathname);
    setPhase({ kind: "welcome" });
  }, []);

  useEffect(() => {
    api.setOnUnauthorized(reset);
    return () => api.setOnUnauthorized(undefined);
  }, [reset]);

  const start = useCallback(async () => {
    if (!api.hasToken()) return setPhase({ kind: "welcome" });
    setPhase({ kind: "starting" });
    try {
      const p = await api.profile();
      setProfile(p);
      setPhase({ kind: "app" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setPhase({ kind: "start-error", message: errorMessage(e, "opening your profile") });
    }
  }, []);

  useEffect(() => {
    start();
  }, [start]);

  const loadSaved = useCallback(async () => {
    setSavedError(null);
    try {
      setSaved((await api.saved()).picks);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setSavedError(errorMessage(e, "loading your saved picks"));
    }
  }, []);

  useEffect(() => {
    if (phase.kind === "app") loadSaved();
  }, [phase.kind, loadSaved, session]);

  useEffect(() => {
    const onHash = () => setTabState(tabFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const savedIds = useMemo(() => new Set((saved ?? []).map((p) => p.id)), [saved]);

  const onVerdict = useCallback(
    async (pick: Pick, v: Verdict): Promise<string | null> => {
      if (!profile) return null;
      const before = profile;
      const current = verdictIn(before, pick.artist_name);
      const next: Verdict | null = current === v ? null : v;
      setProfile((p) => (p ? withVerdict(p, pick.artist_name, next) : p));
      try {
        if (next === null) {
          const updated = await api.removeArtist(pick.artist_name);
          setProfile(updated);
        } else {
          const r = await api.feedback(pick.artist_name, next);
          setProfile((p) => (p ? { ...p, counts: { ...r.counts } } : p));
        }
        return null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        setProfile((p) => (p ? withVerdict(p, pick.artist_name, current) : p));
        return errorMessage(e, next === null ? "clearing your verdict" : "saving your verdict");
      }
    },
    [profile],
  );

  const onToggleSave = useCallback(
    async (pick: Pick): Promise<string | null> => {
      const isSaved = savedIds.has(pick.id);
      // optimistic
      setSaved((s) =>
        isSaved ? (s ?? []).filter((x) => x.id !== pick.id) : [...(s ?? []), { ...pick, saved_at: new Date().toISOString() }],
      );
      try {
        if (isSaved) await api.unsave(pick.id);
        else {
          const real = await api.save(pick.id);
          setSaved((s) => (s ?? []).map((x) => (x.id === pick.id ? real : x)));
        }
        return null;
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        if (isSaved && e instanceof ApiError && e.status === 404) return null; // already gone
        setSaved((s) => (isSaved ? [...(s ?? []), pick as SavedPick] : (s ?? []).filter((x) => x.id !== pick.id)));
        if (!isSaved && e instanceof ApiError && e.status === 404)
          return "This pick is from an older set, so it can't be saved now.";
        return errorMessage(e, isSaved ? "removing it from saved" : "saving it");
      }
    },
    [savedIds],
  );

  const onRemoveSaved = useCallback(async (id: string): Promise<string | null> => {
    let removed: SavedPick | undefined;
    setSaved((s) => {
      removed = s?.find((x) => x.id === id);
      return (s ?? []).filter((x) => x.id !== id);
    });
    try {
      await api.unsave(id);
      return null;
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 401)) return null;
      if (removed) {
        const back = removed;
        setSaved((s) => [...(s ?? []), back].sort((a, b) => a.saved_at.localeCompare(b.saved_at)));
      }
      return errorMessage(e, "removing it");
    }
  }, []);

  const needOnboarding = useCallback(() => {
    setTab("chat");
  }, [setTab]);

  if (phase.kind === "starting") {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status" aria-label="Loading Wax">
        <WaxMark size={56} className="text-ink opacity-80" />
      </div>
    );
  }

  if (phase.kind === "start-error") {
    return (
      <div className="safe-x mx-auto max-w-column" style={{ paddingTop: "calc(var(--safe-top) + 4rem)" }}>
        <Notice tone="error" title="Wax didn't open" action={<button className="btn-primary" onClick={start}>Try again</button>}>
          {phase.message}
        </Notice>
      </div>
    );
  }

  if (phase.kind === "welcome" || !profile) {
    return (
      <Welcome
        onDone={(p, openTab = "chat") => {
          setProfile(p);
          setSession((n) => n + 1);
          setTab(openTab);
          setPhase({ kind: "app" });
        }}
      />
    );
  }

  return (
    <>
      <Chat
        key={`chat-${session}`}
        active={tab === "chat"}
        profile={profile}
        verdictFor={(name) => verdictIn(profile, name)}
        isSaved={(id) => savedIds.has(id)}
        onProfile={setProfile}
        onVerdict={onVerdict}
        onToggleSave={onToggleSave}
      />
      <Today
        key={session}
        active={tab === "today"}
        onboarded={profile.onboarded}
        verdictFor={(name) => verdictIn(profile, name)}
        isSaved={(id) => savedIds.has(id)}
        onVerdict={onVerdict}
        onToggleSave={onToggleSave}
        onNeedOnboarding={needOnboarding}
      />
      <Saved active={tab === "saved"} saved={saved} error={savedError} onRetry={loadSaved} onRemove={onRemoveSaved} onGoToday={() => setTab("chat")} />
      <You active={tab === "you"} profile={profile} onProfile={setProfile} onDeleted={reset} />
      <TabBar tab={tab} onChange={setTab} savedCount={saved?.length ?? 0} />
    </>
  );
}
