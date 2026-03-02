import { useCallback, useRef, useState } from "react";

interface InputBarProps {
  onSend: (text: string) => void;
  onCommandOpen: () => void;
  disabled?: boolean;
  sessionEnded?: boolean;
  onNewSession?: () => void;
}

export function InputBar({
  onSend,
  onCommandOpen,
  disabled = false,
  sessionEnded = false,
  onNewSession,
}: InputBarProps) {
  const [text, setText] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const handleSubmit = useCallback(() => {
    const trimmed = text.trim();
    if (!trimmed || disabled) return;
    onSend(trimmed);
    setText("");
    // Reset textarea height
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  }, [text, disabled, onSend]);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const handleInput = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setText(e.target.value);
    // Auto-expand up to 4 lines
    const el = e.target;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 96) + "px";
  };

  if (sessionEnded) {
    return (
      <div className="flex-shrink-0 border-t border-gray-200 dark:border-gray-700 p-3" style={{ paddingBottom: "calc(0.75rem + var(--safe-bottom))" }}>
        <button
          onClick={onNewSession}
          className="w-full py-3 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-medium transition-colors"
        >
          Start New Session
        </button>
      </div>
    );
  }

  return (
    <div
      className="flex-shrink-0 border-t border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900"
      style={{ paddingBottom: "var(--safe-bottom)" }}
    >
      <div className="flex items-end gap-2 p-2">
        <button
          onClick={onCommandOpen}
          className="flex-shrink-0 w-10 h-10 flex items-center justify-center rounded-lg hover:bg-gray-100 dark:hover:bg-gray-800 text-gray-500"
          aria-label="Open commands"
        >
          <span className="text-lg font-mono">/</span>
        </button>

        <textarea
          ref={textareaRef}
          value={text}
          onChange={handleInput}
          onKeyDown={handleKeyDown}
          placeholder="Type a message..."
          rows={1}
          className="flex-1 resize-none rounded-xl border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 px-4 py-2.5 text-[15px] focus:outline-none focus:ring-2 focus:ring-brand-500 focus:border-transparent placeholder-gray-400"
          style={{ maxHeight: "96px" }}
        />

        <button
          onClick={handleSubmit}
          disabled={!text.trim() || disabled}
          className="flex-shrink-0 w-10 h-10 flex items-center justify-center rounded-lg bg-brand-500 hover:bg-brand-600 text-white disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
          aria-label="Send message"
        >
          <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M5 12h14M12 5l7 7-7 7" />
          </svg>
        </button>
      </div>
    </div>
  );
}
