import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { ChatMessage, Pick, ProfileSummary, Verdict } from "../api/types";
import { PickCard } from "../components/PickCard";
import { WaxMark } from "../components/WaxMark";
import { errorMessage } from "../lib/messages";

interface Props {
  active: boolean;
  profile: ProfileSummary;
  verdictFor: (artist: string) => Verdict | null;
  isSaved: (pickId: string) => boolean;
  onProfile: (p: ProfileSummary) => void;
  onVerdict: (pick: Pick, v: Verdict) => Promise<string | null>;
  onToggleSave: (pick: Pick) => Promise<string | null>;
}

const TOKEN_RE = /(\[[^\]]+\]\(https?:\/\/[^\s)]+\)|\*\*[^*]+\*\*|\*[^*]+\*)/g;

function renderInline(line: string, keyPrefix: string) {
  const parts = line.split(TOKEN_RE);
  return parts.map((part, i) => {
    const key = `${keyPrefix}-${i}`;
    if (part.startsWith("[")) {
      const m = part.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
      if (m) {
        return (
          <a
            key={key}
            href={m[2]}
            target="_blank"
            rel="noopener noreferrer"
            className="font-semibold text-stock underline decoration-stock/40 underline-offset-2"
          >
            {m[1]}
          </a>
        );
      }
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return (
        <strong key={key} className="font-semibold text-ink">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("*") && part.endsWith("*") && part.length > 2) {
      return <em key={key}>{part.slice(1, -1)}</em>;
    }
    return <Fragment key={key}>{part}</Fragment>;
  });
}

function FormattedText({ text }: { text: string }) {
  const paragraphs = text.split(/\n{2,}/).filter((p) => p.trim());
  return (
    <div className="space-y-2.5 text-[0.96875rem] leading-[1.55] text-ink/95">
      {paragraphs.map((para, pi) => {
        const lines = para.split("\n");
        return (
          <p key={pi} className="whitespace-pre-wrap [overflow-wrap:anywhere]">
            {lines.map((ln, li) => (
              <Fragment key={li}>
                {li > 0 ? <br /> : null}
                {renderInline(ln, `${pi}-${li}`)}
              </Fragment>
            ))}
          </p>
        );
      })}
    </div>
  );
}

export function Chat({ active, profile, verdictFor, isSaved, onProfile, onVerdict, onToggleSave }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string | null>>({});
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const loadHistory = useCallback(async () => {
    try {
      const r = await api.chatHistory();
      setMessages(r.messages);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setError(errorMessage(e, "loading your conversation"));
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    loadHistory();
  }, [loadHistory]);

  useEffect(() => {
    if (active && loaded) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }, [messages.length, sending, active, loaded]);

  async function sendText(raw: string) {
    const clean = raw.trim();
    if (!clean || sending) return;
    setError(null);
    setSending(true);
    setInput("");

    const optimistic: ChatMessage = {
      id: `local-${Date.now()}`,
      role: "user",
      text: clean,
      picks: [],
      created_at: new Date().toISOString(),
    };
    setMessages((m) => [...m, optimistic]);

    try {
      const res = await api.chat(clean);
      onProfile(res.profile);
      setMessages((m) => [...m, res.message]);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setMessages((m) => m.filter((x) => x.id !== optimistic.id));
      setInput(clean);
      setError(errorMessage(e, "talking to Wax"));
    } finally {
      setSending(false);
    }
  }

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    await sendText(input);
  }

  async function resetChat() {
    if (resetting || sending) return;
    setResetting(true);
    setError(null);
    try {
      await api.resetChat();
      setMessages([]);
      setNotes({});
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return;
      setError(errorMessage(e, "starting a new chat"));
    } finally {
      setResetting(false);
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

  const hasArtists = profile.counts.liked + profile.counts.known > 0;
  const starters = hasArtists
    ? ["Find me something new", "Deep cuts only", "Something quieter and late-night"]
    : ["More like Burial", "Give me deep-cut experimental hip-hop", "Warm ambient & slowcore"];

  return (
    <main
      hidden={!active}
      className="safe-x mx-auto max-w-column"
      style={{
        paddingTop: "calc(var(--safe-top) + 1rem)",
        paddingBottom: "calc(var(--tabbar-h) + var(--safe-bottom) + 6.5rem)",
      }}
    >
      <div className="flex min-h-[44px] items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <WaxMark size={26} className="text-ink" />
          <span className="font-serif text-[1.375rem] font-semibold tracking-[-0.01em]">Wax</span>
        </div>
        {messages.length > 0 ? (
          <button type="button" className="btn-quiet px-4 text-sm" onClick={resetChat} disabled={resetting || sending}>
            {resetting ? "Clearing…" : "New chat"}
          </button>
        ) : null}
      </div>

      {loaded && messages.length === 0 ? (
        <section className="mt-6 space-y-5">
          <div className="rounded-[1.25rem] bg-card p-5 shadow-[0_1px_0_rgb(var(--line))]">
            <h1 className="font-serif text-[1.625rem] font-semibold leading-[1.2] tracking-[-0.015em]">
              {hasArtists ? "What are you in the mood for?" : "Tell me what you're into."}
            </h1>
            <p className="mt-2 text-[0.9375rem] leading-relaxed text-muted">
              {hasArtists
                ? `I have ${profile.counts.liked + profile.counts.known} ${profile.counts.liked + profile.counts.known === 1 ? "artist" : "artists"} in your taste profile. Ask for picks, steer toward a vibe, type any artist for their discography, or paste a Spotify, Apple Music, or Bandcamp playlist link.`
                : "Name even a single artist you love, describe a mood, or paste a Spotify, Apple Music, or Bandcamp playlist link to start digging."}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {starters.map((prompt) => (
              <button
                key={prompt}
                type="button"
                disabled={sending}
                onClick={() => sendText(prompt)}
                className="min-h-[44px] rounded-full border border-line bg-card px-4 py-2 text-left text-[0.9375rem] font-medium text-ink transition-colors hover:border-stock"
              >
                {prompt}
              </button>
            ))}
          </div>
        </section>
      ) : null}

      {messages.length > 0 ? (
        <ol className="mt-5 space-y-5" aria-label="Conversation with Wax">
          {messages.map((msg) => (
            <li key={msg.id} className="wax-in">
              {msg.role === "user" ? (
                <div className="flex justify-end">
                  <div className="max-w-[85%] rounded-[1.25rem] rounded-br-md bg-stock px-4 py-3 text-[0.96875rem] leading-snug text-stock-ink [overflow-wrap:anywhere]">
                    {msg.text}
                  </div>
                </div>
              ) : (
                <div className="space-y-4">
                  {msg.text ? (
                    <div className="rounded-[1.25rem] rounded-bl-md bg-card px-4 py-3.5 shadow-[0_1px_0_rgb(var(--line))]">
                      <FormattedText text={msg.text} />
                    </div>
                  ) : null}
                  {msg.picks.length > 0 ? (
                    <ol className="space-y-6" aria-label="Recommended artists">
                      {msg.picks.map((p) => (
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
                  ) : null}
                  {msg.outro ? (
                    <div className="rounded-[1.25rem] rounded-bl-md bg-card px-4 py-3.5 shadow-[0_1px_0_rgb(var(--line))]">
                      <FormattedText text={msg.outro} />
                    </div>
                  ) : null}
                </div>
              )}
            </li>
          ))}
        </ol>
      ) : null}

      {sending ? (
        <div className="mt-5 flex items-center gap-3 rounded-[1.25rem] bg-card px-4 py-3.5 text-[0.9375rem] text-muted shadow-[0_1px_0_rgb(var(--line))]" role="status">
          <WaxMark size={22} className="wax-spin shrink-0 text-stock" />
          <span>Digging through the crates…</span>
        </div>
      ) : null}

      {error ? (
        <p role="alert" className="mt-4 rounded-xl bg-card px-4 py-3 text-[0.9375rem] text-alert">
          {error}
        </p>
      ) : null}

      <div ref={bottomRef} />

      <form
        onSubmit={onSubmit}
        className="fixed inset-x-0 z-10 border-t border-line bg-paper/95 px-3 py-2.5 backdrop-blur"
        style={{
          bottom: "calc(var(--tabbar-h) + var(--safe-bottom))",
          paddingLeft: "max(0.75rem, var(--safe-left))",
          paddingRight: "max(0.75rem, var(--safe-right))",
        }}
      >
        <div className="mx-auto flex max-w-column items-end gap-2">
          <textarea
            ref={inputRef}
            rows={1}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                sendText(input);
              }
            }}
            disabled={sending}
            placeholder="Ask Wax, name an artist, or paste a playlist…"
            aria-label="Message Wax"
            className="max-h-28 min-h-[44px] flex-1 resize-none rounded-2xl border border-line bg-card px-3.5 py-2.5 text-base leading-snug text-ink placeholder:text-muted focus:border-stock focus:outline-none disabled:opacity-60"
          />
          <button
            type="submit"
            disabled={sending || !input.trim()}
            aria-label="Send message"
            className="btn-primary h-[44px] shrink-0 px-4"
          >
            Send
          </button>
        </div>
      </form>
    </main>
  );
}
