import { useId, useRef, useState } from "react";
import { mergeArtists, splitArtistInput } from "../lib/artists";

interface Props {
  artists: string[];
  onChange: (artists: string[]) => void;
  max: number;
  label: string;
  hint?: string;
  placeholder?: string;
  disabled?: boolean;
}

/** A text field that turns names into removable chips. Enter, comma or a pasted list adds them. */
export function ArtistChips({ artists, onChange, max, label, hint, placeholder, disabled }: Props) {
  const [text, setText] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const id = useId();
  const full = artists.length >= max;

  function commit(raw: string) {
    const names = splitArtistInput(raw);
    if (!names.length) return;
    const r = mergeArtists(artists, names, max);
    onChange(r.artists);
    if (r.overflow.length) setNote(`That's the most you can add at once (${max}). Left out: ${r.overflow.join(", ")}.`);
    else if (r.duplicates.length) setNote(`Already on your list: ${r.duplicates.join(", ")}.`);
    else setNote(null);
  }

  function remove(i: number) {
    const name = artists[i];
    onChange(artists.filter((_, j) => j !== i));
    setNote(`Removed ${name}.`);
    inputRef.current?.focus();
  }

  return (
    <div>
      <label htmlFor={id} className="block text-[0.9375rem] font-semibold">
        {label}
      </label>
      {hint ? (
        <p id={`${id}-hint`} className="mt-1 text-sm text-muted">
          {hint}
        </p>
      ) : null}

      <div className="mt-3 rounded-2xl border border-line bg-card p-2 focus-within:border-stock">
        {artists.length > 0 ? (
          <ul className="flex flex-wrap gap-2 p-1" aria-label="Artists added">
            {artists.map((name, i) => (
              <li key={name.toLowerCase()} className="wax-in">
                <span className="inline-flex max-w-full items-center rounded-full bg-stock pl-3.5 text-stock-ink">
                  <span className="truncate py-1.5 text-[0.9375rem] font-medium">{name}</span>
                  <button
                    type="button"
                    onClick={() => remove(i)}
                    disabled={disabled}
                    className="-my-1 ml-0.5 flex h-11 w-11 shrink-0 items-center justify-center rounded-full"
                    aria-label={`Remove ${name}`}
                  >
                    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
                      <path d="M2 2l8 8M10 2l-8 8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
                    </svg>
                  </button>
                </span>
              </li>
            ))}
          </ul>
        ) : null}
        <div className="flex items-center gap-2">
          <input
            ref={inputRef}
            id={id}
            type="text"
            inputMode="text"
            autoComplete="off"
            autoCorrect="off"
            autoCapitalize="words"
            spellCheck={false}
            enterKeyHint="done"
            disabled={disabled || full}
            aria-describedby={hint ? `${id}-hint` : undefined}
            placeholder={full ? `That's ${max}, the most for now` : placeholder}
            value={text}
            onChange={(e) => {
              const v = e.target.value;
              if (/[,;\n]/.test(v)) {
                const parts = v.split(/[,;\n]/);
                const rest = parts.pop() ?? "";
                commit(parts.join(","));
                setText(rest.trimStart());
              } else {
                setText(v);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                commit(text);
                setText("");
              } else if (e.key === "Backspace" && text === "" && artists.length) {
                remove(artists.length - 1);
              }
            }}
            onPaste={(e) => {
              const pasted = e.clipboardData.getData("text");
              if (/[,;\n]/.test(pasted)) {
                e.preventDefault();
                commit(text + pasted);
                setText("");
              }
            }}
            onBlur={() => {
              if (text.trim()) {
                commit(text);
                setText("");
              }
            }}
            className="min-h-[44px] w-full min-w-0 flex-1 bg-transparent px-2 text-base text-ink placeholder:text-muted focus:outline-none disabled:opacity-60"
          />
          {text.trim() ? (
            <button
              type="button"
              className="btn-quiet shrink-0 px-4"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                commit(text);
                setText("");
                inputRef.current?.focus();
              }}
            >
              Add
            </button>
          ) : null}
        </div>
      </div>
      <p className="mt-2 min-h-[1.25rem] text-sm text-muted" aria-live="polite">
        {note}
      </p>
    </div>
  );
}
