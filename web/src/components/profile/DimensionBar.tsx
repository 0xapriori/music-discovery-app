import type { TasteDimension } from "../../types/models";

interface DimensionBarProps {
  dimension: TasteDimension;
}

export function DimensionBar({ dimension }: DimensionBarProps) {
  const pct = (dimension.score / 10) * 100;

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-sm">
        <span className="font-medium text-gray-700 dark:text-gray-300">
          {dimension.name.replace(/_/g, " ")}
        </span>
        <span className="text-gray-500 dark:text-gray-400 tabular-nums">
          {dimension.score.toFixed(1)}
        </span>
      </div>
      <div className="h-2 bg-gray-200 dark:bg-gray-700 rounded-full overflow-hidden">
        <div
          className="h-full bg-brand-500 rounded-full transition-all duration-500"
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}
