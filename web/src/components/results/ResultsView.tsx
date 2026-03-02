import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { Recommendation } from "../../types/models";
import { Header } from "../layout/Header";
import { ResultCard } from "./ResultCard";

type SortMode = "score-desc" | "score-asc" | "alpha";

// ResultsView reads recommendations from sessionStorage (set by ChatView)
// or falls back to empty state.
export function ResultsView() {
  const navigate = useNavigate();
  const [sortMode, setSortMode] = useState<SortMode>("score-desc");

  // Try to get data from sessionStorage
  const stored = sessionStorage.getItem("recommendations");
  const summary = sessionStorage.getItem("sessionSummary");
  const recommendations: Recommendation[] = stored ? JSON.parse(stored) : [];

  const sorted = useMemo(() => {
    const copy = [...recommendations];
    switch (sortMode) {
      case "score-desc":
        return copy.sort((a, b) => (b.score ?? 0) - (a.score ?? 0));
      case "score-asc":
        return copy.sort((a, b) => (a.score ?? 0) - (b.score ?? 0));
      case "alpha":
        return copy.sort((a, b) => a.artist_name.localeCompare(b.artist_name));
    }
  }, [recommendations, sortMode]);

  const sortSelect = (
    <select
      value={sortMode}
      onChange={(e) => setSortMode(e.target.value as SortMode)}
      className="text-sm border border-gray-200 dark:border-gray-700 rounded-lg px-2 py-1 bg-white dark:bg-gray-800"
    >
      <option value="score-desc">Score High&rarr;Low</option>
      <option value="score-asc">Score Low&rarr;High</option>
      <option value="alpha">Alphabetical</option>
    </select>
  );

  if (recommendations.length === 0) {
    return (
      <>
        <Header title="Recommendations" backTo="/chat" />
        <div className="flex-1 flex flex-col items-center justify-center px-6 text-center">
          <p className="text-gray-500 dark:text-gray-400 mb-4">
            No recommendations yet. Keep chatting!
          </p>
          <button
            onClick={() => navigate("/chat")}
            className="px-6 py-2.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-medium transition-colors"
          >
            Back to Chat
          </button>
        </div>
      </>
    );
  }

  return (
    <>
      <Header title="Recommendations" backTo="/chat" rightAction={sortSelect} />
      <div className="flex-1 overflow-y-auto px-4 py-4">
        {summary && (
          <div className="mb-4 px-4 py-3 bg-gray-50 dark:bg-gray-800 rounded-xl text-sm text-gray-600 dark:text-gray-400 italic">
            "{summary}"
          </div>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {sorted.map((rec, i) => (
            <ResultCard key={i} recommendation={rec} />
          ))}
        </div>
      </div>
    </>
  );
}
