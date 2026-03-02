import { useEffect, useRef } from "react";

interface CommandOption {
  command: string;
  label: string;
  description: string;
  needsArgs?: boolean;
  argsPlaceholder?: string;
}

const COMMANDS: CommandOption[] = [
  { command: "new", label: "New Round", description: "Start a fresh discovery round" },
  { command: "profile", label: "View Profile", description: "See your taste profile" },
  { command: "add", label: "Add Artists", description: "Add artists to your profile", needsArgs: true, argsPlaceholder: "Artist1, Artist2, ..." },
  { command: "save", label: "Save Profile", description: "Save your current profile" },
  { command: "help", label: "Help", description: "Show available commands" },
];

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onCommand: (command: string, args?: string) => void;
}

export function CommandPalette({ open, onClose, onCommand }: CommandPaletteProps) {
  const overlayRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handleEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", handleEsc);
    return () => document.removeEventListener("keydown", handleEsc);
  }, [open, onClose]);

  if (!open) return null;

  const handleCommand = (cmd: CommandOption) => {
    if (cmd.needsArgs) {
      const args = prompt(cmd.argsPlaceholder || "Enter arguments:");
      if (args) {
        onCommand(cmd.command, args);
      }
    } else {
      onCommand(cmd.command);
    }
    onClose();
  };

  return (
    <div
      ref={overlayRef}
      className="fixed inset-0 z-50 flex items-end sm:items-center sm:justify-center"
      onClick={(e) => {
        if (e.target === overlayRef.current) onClose();
      }}
    >
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/30" />

      {/* Panel */}
      <div className="relative w-full sm:max-w-sm bg-white dark:bg-gray-800 rounded-t-2xl sm:rounded-2xl overflow-hidden shadow-xl">
        <div className="px-4 pt-4 pb-2">
          <h3 className="text-sm font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wider">
            Commands
          </h3>
        </div>
        <div className="pb-safe">
          {COMMANDS.map((cmd) => (
            <button
              key={cmd.command}
              onClick={() => handleCommand(cmd)}
              className="w-full flex items-center gap-3 px-4 py-3.5 hover:bg-gray-50 dark:hover:bg-gray-700/50 transition-colors text-left"
              style={{ minHeight: "56px" }}
            >
              <span className="w-8 h-8 flex items-center justify-center rounded-lg bg-gray-100 dark:bg-gray-700 text-sm font-mono text-gray-600 dark:text-gray-300">
                /
              </span>
              <div className="flex-1 min-w-0">
                <p className="font-medium text-sm">{cmd.label}</p>
                <p className="text-xs text-gray-500 dark:text-gray-400">
                  {cmd.description}
                </p>
              </div>
            </button>
          ))}
        </div>
        <div className="px-4 pb-4 pt-2" style={{ paddingBottom: "calc(1rem + var(--safe-bottom))" }}>
          <button
            onClick={onClose}
            className="w-full py-2.5 rounded-xl border border-gray-200 dark:border-gray-700 text-sm font-medium hover:bg-gray-50 dark:hover:bg-gray-700/50 transition-colors"
          >
            Cancel
          </button>
        </div>
      </div>
    </div>
  );
}
