import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import type { TasteProfile } from "../../types/models";
import { Header } from "../layout/Header";
import { DimensionBar } from "./DimensionBar";

export function ProfileView() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [profile, setProfile] = useState<TasteProfile | null>(null);
  const [loading, setLoading] = useState(true);

  // Try sessionStorage first, then API
  useEffect(() => {
    const stored = sessionStorage.getItem("profile");
    if (stored) {
      setProfile(JSON.parse(stored));
      setLoading(false);
      return;
    }

    const userId = searchParams.get("user");
    if (userId) {
      fetch(`/api/profiles/${encodeURIComponent(userId)}`)
        .then((res) => {
          if (!res.ok) throw new Error("Not found");
          return res.json();
        })
        .then((data) => {
          setProfile(data);
          setLoading(false);
        })
        .catch(() => setLoading(false));
    } else {
      setLoading(false);
    }
  }, [searchParams]);

  if (loading) {
    return (
      <>
        <Header title="Your Taste Profile" backTo="/chat" />
        <div className="flex-1 flex items-center justify-center">
          <div className="w-6 h-6 border-2 border-brand-500 border-t-transparent rounded-full animate-spin" />
        </div>
      </>
    );
  }

  if (!profile) {
    return (
      <>
        <Header title="Your Taste Profile" backTo="/chat" />
        <div className="flex-1 flex flex-col items-center justify-center px-6 text-center">
          <p className="text-gray-500 dark:text-gray-400 mb-4">
            No profile yet. Keep chatting to build your taste profile!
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

  const sortedDimensions = [...profile.dimensions].sort(
    (a, b) => b.score - a.score
  );

  return (
    <>
      <Header title="Your Taste Profile" backTo="/chat" />
      <div className="flex-1 overflow-y-auto px-4 py-4 space-y-6">
        {/* Summary */}
        {profile.summary && (
          <div className="px-4 py-3 bg-gray-50 dark:bg-gray-800 rounded-xl text-sm text-gray-600 dark:text-gray-400 italic leading-relaxed">
            "{profile.summary}"
          </div>
        )}

        {/* Dimensions */}
        {sortedDimensions.length > 0 && (
          <div>
            <h2 className="text-sm font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wider mb-3">
              Taste Dimensions
            </h2>
            <div className="space-y-3">
              {sortedDimensions.map((dim) => (
                <DimensionBar key={dim.name} dimension={dim} />
              ))}
            </div>
          </div>
        )}

        {/* Known Artists */}
        {profile.known_artists.length > 0 && (
          <div>
            <h2 className="text-sm font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wider mb-3">
              Known Artists ({profile.known_artists.length})
            </h2>
            <div className="flex flex-wrap gap-2">
              {profile.known_artists.map((artist) => (
                <span
                  key={artist.name}
                  className="px-3 py-1.5 text-sm rounded-full bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300"
                >
                  {artist.name}
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Anti-preferences */}
        {profile.anti_preferences.length > 0 && (
          <div>
            <h2 className="text-sm font-semibold text-gray-500 dark:text-gray-400 uppercase tracking-wider mb-3">
              Won't Like
            </h2>
            <ul className="space-y-1.5 text-sm text-gray-600 dark:text-gray-400">
              {profile.anti_preferences.map((pref, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className="text-gray-400 mt-0.5">&bull;</span>
                  {pref}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </>
  );
}
