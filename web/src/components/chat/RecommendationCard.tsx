import { useState } from "react";
import type { Recommendation } from "../../types/models";

interface RecommendationCardProps {
  recommendation: Recommendation;
}

function scoreColor(score: number): string {
  if (score >= 8) return "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200";
  if (score >= 6) return "bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-200";
  return "bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-200";
}

function searchUrl(platform: string, artist: string): string {
  const q = encodeURIComponent(artist);
  switch (platform) {
    case "spotify":
      return `https://open.spotify.com/search/${q}`;
    case "youtube":
      return `https://www.youtube.com/results?search_query=${q}`;
    case "bandcamp":
      return `https://bandcamp.com/search?q=${q}`;
    default:
      return "#";
  }
}

export function RecommendationCard({ recommendation: rec }: RecommendationCardProps) {
  const [expanded, setExpanded] = useState(false);

  return (
    <div className="mx-4 my-2 rounded-xl border border-gray-200 dark:border-gray-700 overflow-hidden">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full text-left px-4 py-3 flex items-start justify-between gap-2 hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors"
      >
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2">
            <span className="font-semibold truncate">{rec.artist_name}</span>
            {rec.score != null && (
              <span className={`text-xs font-medium px-1.5 py-0.5 rounded ${scoreColor(rec.score)}`}>
                {rec.score}/10
              </span>
            )}
          </div>
          {rec.headline && (
            <p className="text-sm text-gray-500 dark:text-gray-400 italic truncate mt-0.5">
              "{rec.headline}"
            </p>
          )}
        </div>
        <span className="text-xs text-gray-400 flex-shrink-0 mt-1">
          {expanded ? "less" : "more"}
        </span>
      </button>

      {expanded && (
        <div className="px-4 pb-3 border-t border-gray-100 dark:border-gray-800 pt-3 text-sm space-y-3">
          {rec.why_youll_love_it && (
            <div>
              <p className="font-medium text-gray-700 dark:text-gray-300 mb-1">
                Why you'll love them:
              </p>
              <p className="text-gray-600 dark:text-gray-400 leading-relaxed">
                {rec.why_youll_love_it}
              </p>
            </div>
          )}

          {(rec.start_with_album || rec.start_with_tracks.length > 0) && (
            <div>
              {rec.start_with_album && (
                <p className="text-gray-600 dark:text-gray-400">
                  <span className="font-medium text-gray-700 dark:text-gray-300">
                    Start with:{" "}
                  </span>
                  {rec.start_with_album}
                </p>
              )}
              {rec.start_with_tracks.length > 0 && (
                <ul className="mt-1 ml-4 list-disc text-gray-600 dark:text-gray-400">
                  {rec.start_with_tracks.map((track, i) => (
                    <li key={i}>{track}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <div className="flex flex-wrap gap-2 pt-1">
            {rec.bandcamp_url && (
              <a
                href={rec.bandcamp_url}
                target="_blank"
                rel="noopener noreferrer"
                className="px-3 py-1.5 text-xs font-medium rounded-lg bg-[#1DA0C3] text-white hover:bg-[#1590b0] transition-colors"
              >
                Listen on Bandcamp
              </a>
            )}
            {!rec.bandcamp_url && (
              <a
                href={searchUrl("bandcamp", rec.artist_name)}
                target="_blank"
                rel="noopener noreferrer"
                className="px-3 py-1.5 text-xs font-medium rounded-lg border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
              >
                Bandcamp
              </a>
            )}
            {(["spotify", "youtube"] as const).map((p) => (
              <a
                key={p}
                href={searchUrl(p, rec.artist_name)}
                target="_blank"
                rel="noopener noreferrer"
                className="px-3 py-1.5 text-xs font-medium rounded-lg border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors capitalize"
              >
                {p}
              </a>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
