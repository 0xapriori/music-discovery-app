import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";

export function LandingView() {
  const navigate = useNavigate();
  const [profiles, setProfiles] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/profiles")
      .then((res) => {
        if (!res.ok) throw new Error("Failed to fetch");
        return res.json();
      })
      .then((data) => {
        setProfiles(data.profiles || []);
        setLoading(false);
      })
      .catch(() => {
        setError("Could not connect to the server.");
        setLoading(false);
      });
  }, []);

  return (
    <div className="flex-1 flex flex-col items-center justify-center px-6">
      <div className="w-full max-w-sm text-center">
        <h1 className="text-3xl font-bold tracking-tight mb-2">
          Music Discovery
        </h1>
        <h2 className="text-3xl font-bold tracking-tight text-brand-500 mb-4">
          Agent
        </h2>
        <p className="text-gray-500 dark:text-gray-400 mb-8">
          Find new artists you'll love through conversation.
        </p>

        <button
          onClick={() => navigate("/chat")}
          disabled={!!error}
          className="w-full py-3 px-6 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-medium text-base transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
        >
          Start Discovering
        </button>

        {error && (
          <p className="mt-4 text-sm text-red-500 dark:text-red-400">
            {error}
          </p>
        )}

        {!error && profiles.length > 0 && (
          <div className="mt-8">
            <p className="text-sm text-gray-400 dark:text-gray-500 mb-3">
              &mdash; or resume a profile &mdash;
            </p>
            <div className="space-y-2">
              {profiles.map((name) => (
                <button
                  key={name}
                  onClick={() => navigate(`/chat?resume=${encodeURIComponent(name)}`)}
                  className="w-full flex items-center justify-between px-4 py-3 rounded-xl border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors"
                >
                  <span className="font-medium">{name}</span>
                  <svg className="w-4 h-4 text-gray-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
                  </svg>
                </button>
              ))}
            </div>
          </div>
        )}

        {!error && loading && (
          <div className="mt-8 space-y-2">
            {[1, 2].map((i) => (
              <div
                key={i}
                className="h-12 rounded-xl bg-gray-100 dark:bg-gray-800 animate-pulse"
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
