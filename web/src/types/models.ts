export interface ArtistProfile {
  name: string;
  genres: string[];
  reasons_liked: string[];
}

export interface TasteDimension {
  name: string;
  score: number;
  description: string;
}

export interface TasteProfile {
  user_id: string;
  known_artists: ArtistProfile[];
  dimensions: TasteDimension[];
  summary: string;
  anti_preferences: string[];
}

export interface Recommendation {
  artist_name: string;
  headline: string;
  score?: number;
  why_youll_love_it: string;
  start_with_album: string;
  start_with_tracks: string[];
  bandcamp_url?: string;
}

export interface RecommendationsData {
  user_id: string;
  date: string;
  session_summary: string;
  recommendations: Recommendation[];
}
