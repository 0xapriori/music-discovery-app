import type { Recommendation } from "../../types/models";

interface ResultCardProps {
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

export function ResultCard({ recommendation: rec }: ResultCardProps) {
  return (
    <div className="rounded-xl border border-gray-200 dark:border-gray-700 p-5 space-y-3">
      {/* Header */}
      <div className="flex items-start justify-between gap-2">
        <div className="flex-1 min-w-0">
          <h3 className="text-lg font-bold">{rec.artist_name}</h3>
          {rec.headline && (
            <p className="text-sm text-gray-500 dark:text-gray-400 italic mt-0.5">
              "{rec.headline}"
            </p>
          )}
        </div>
        {rec.score != null && (
          <span className={`text-sm font-bold px-2.5 py-1 rounded-lg flex-shrink-0 ${scoreColor(rec.score)}`}>
            {rec.score}
          </span>
        )}
      </div>

      {/* Why */}
      {rec.why_youll_love_it && (
        <div>
          <p className="text-sm font-medium text-gray-700 dark:text-gray-300 mb-1">
            Why you'll love them:
          </p>
          <p className="text-sm text-gray-600 dark:text-gray-400 leading-relaxed">
            {rec.why_youll_love_it}
          </p>
        </div>
      )}

      {/* Start with */}
      {(rec.start_with_album || rec.start_with_tracks.length > 0) && (
        <div>
          {rec.start_with_album && (
            <p className="text-sm text-gray-600 dark:text-gray-400">
              <span className="font-medium text-gray-700 dark:text-gray-300">
                Start with:{" "}
              </span>
              {rec.start_with_album}
            </p>
          )}
          {rec.start_with_tracks.length > 0 && (
            <ul className="mt-1 ml-4 list-disc text-sm text-gray-600 dark:text-gray-400">
              {rec.start_with_tracks.map((track, i) => (
                <li key={i}>{track}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Links */}
      <div className="flex gap-2 pt-1">
        {(["spotify", "youtube", "bandcamp"] as const).map((p) => (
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
  );
}
