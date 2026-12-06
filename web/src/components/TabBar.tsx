export type Tab = "chat" | "today" | "saved" | "you";

const TABS: { id: Tab; label: string; icon: JSX.Element }[] = [
  {
    id: "chat",
    label: "Chat",
    icon: (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          d="M5 6.5A2.5 2.5 0 0 1 7.5 4h9A2.5 2.5 0 0 1 19 6.5v7A2.5 2.5 0 0 1 16.5 16H10l-4.2 3.4a.5.5 0 0 1-.8-.4V6.5z"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinejoin="round"
        />
      </svg>
    ),
  },
  {
    id: "today",
    label: "Today",
    icon: (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" strokeWidth="1.8" />
        <circle cx="12" cy="12" r="3" fill="currentColor" />
      </svg>
    ),
  },
  {
    id: "saved",
    label: "Saved",
    icon: (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M6 3.5h12v17l-6-4.2-6 4.2z" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: "you",
    label: "You",
    icon: (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="8.5" r="4" fill="none" stroke="currentColor" strokeWidth="1.8" />
        <path d="M4.5 20.5c1.2-4 4-6 7.5-6s6.3 2 7.5 6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
      </svg>
    ),
  },
];

export function TabBar({ tab, onChange, savedCount }: { tab: Tab; onChange: (t: Tab) => void; savedCount: number }) {
  return (
    <nav
      aria-label="Main"
      className="fixed inset-x-0 bottom-0 z-20 border-t border-line bg-card/95 backdrop-blur"
      style={{ paddingBottom: "var(--safe-bottom)", paddingLeft: "var(--safe-left)", paddingRight: "var(--safe-right)" }}
    >
      <ul className="mx-auto grid h-[var(--tabbar-h)] max-w-column grid-cols-4">
        {TABS.map((t) => {
          const on = t.id === tab;
          return (
            <li key={t.id} className="flex">
              <button
                type="button"
                onClick={() => onChange(t.id)}
                aria-current={on ? "page" : undefined}
                className={`relative flex flex-1 flex-col items-center justify-center gap-0.5 text-[0.75rem] font-semibold ${on ? "text-stock" : "text-muted"}`}
              >
                {t.icon}
                <span>
                  {t.label}
                  {t.id === "saved" && savedCount > 0 ? <span className="sr-only">, {savedCount} saved</span> : null}
                </span>
                {t.id === "saved" && savedCount > 0 ? (
                  <span aria-hidden="true" className="absolute left-1/2 top-1.5 ml-2.5 min-w-[1.125rem] rounded-full bg-sticker px-1 text-center text-[0.6875rem] font-bold leading-[1.125rem] text-sticker-ink">
                    {savedCount}
                  </span>
                ) : null}
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
