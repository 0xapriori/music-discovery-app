import type { DiscoveryPhase, DiscoveryStep } from "../../types/messages";

const STEP_LABELS: Record<DiscoveryStep, string> = {
  "web-discovery": "Searching for artists",
  analyzing: "Analyzing candidates",
  writing: "Writing recommendations",
};

const STEPS: DiscoveryStep[] = ["web-discovery", "analyzing", "writing"];

interface ThinkingIndicatorProps {
  phase: DiscoveryPhase | null;
}

export function ThinkingIndicator({ phase }: ThinkingIndicatorProps) {
  if (!phase) {
    return (
      <div className="flex items-center gap-2 px-4 py-2 text-sm text-gray-500 dark:text-gray-400">
        <span className="w-4 h-4 border-2 border-brand-500 border-t-transparent rounded-full animate-spin" />
        Agent is thinking...
      </div>
    );
  }

  return (
    <div className="px-4 py-3 text-sm">
      <p className="font-medium text-gray-700 dark:text-gray-300 mb-2">
        Discovering new music...
      </p>
      <div className="space-y-1.5">
        {STEPS.map((step) => {
          const isCompleted = phase.completedSteps.includes(step);
          const isCurrent = phase.currentStep === step;
          return (
            <div key={step} className="flex items-center gap-2">
              {isCompleted ? (
                <svg className="w-4 h-4 text-green-500" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                </svg>
              ) : isCurrent ? (
                <span className="w-4 h-4 border-2 border-brand-500 border-t-transparent rounded-full animate-spin" />
              ) : (
                <span className="w-4 h-4 rounded-full border-2 border-gray-300 dark:border-gray-600" />
              )}
              <span
                className={
                  isCompleted
                    ? "text-gray-400 dark:text-gray-500 line-through"
                    : isCurrent
                      ? "text-gray-700 dark:text-gray-300 font-medium"
                      : "text-gray-400 dark:text-gray-500"
                }
              >
                {STEP_LABELS[step]}
              </span>
            </div>
          );
        })}
      </div>
      <p className="text-xs text-gray-400 dark:text-gray-500 mt-2">
        This may take a minute or two.
      </p>
    </div>
  );
}
