// Types for the Wax HTTP API v1 (docs/api-v1.md, GET /openapi.json).
// Hand-written from the server's Pydantic models in server/api_v1.py.

export type Mix = "balanced" | "deep" | "safe";
export type Verdict = "love" | "known" | "dislike";
export type Tier = "established" | "mid" | "deep_cut" | "unknown";

export interface RegisterResponse {
  token: string;
  user_id: string;
}

export interface ProfileCounts {
  liked: number;
  known: number;
  disliked: number;
  saved: number;
}

export interface ProfileSummary {
  onboarded: boolean;
  liked_artists: string[];
  known_artists: string[];
  disliked_artists: string[];
  mix_preference: Mix;
  counts: ProfileCounts;
}

export interface PickLinks {
  musicbrainz_url: string | null;
  bandcamp: string;
  apple_music: string;
  spotify?: string | null;
}

export interface Pick {
  id: string;
  artist_name: string;
  /** established | mid | deep_cut | unknown (typed loosely: the server declares it as a plain string). */
  tier: Tier | (string & {});
  listeners: number | null;
  similar_to: string[];
  /** "Title (Year)" */
  albums: string[];
  start_with: string | null;
  cover_url: string | null;
  headline: string;
  reason: string;
  links: PickLinks;
}

export interface PicksRequest {
  count?: number;
  mix?: Mix;
  refresh?: boolean;
}

export interface PicksResponse {
  generated_at: string;
  mix: Mix;
  reused: boolean;
  picks: Pick[];
}

export type PicksState = "none" | "building" | "ready";

export interface PicksStatus {
  state: PicksState;
  generated_at?: string | null;
}

export interface FeedbackResponse {
  artist_name: string;
  verdict: Verdict;
  counts: ProfileCounts;
}

export interface SavedPick extends Pick {
  saved_at: string;
}

export interface SavedList {
  picks: SavedPick[];
}

export interface ImportedPlaylistInfo {
  source: string;
  playlist_name: string;
  imported_count: number;
  added_count: number;
  artists_preview: string[];
}

export interface PlaylistImportResponse extends ImportedPlaylistInfo {
  profile: ProfileSummary;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  outro?: string;
  picks: Pick[];
  created_at: string;
}

export interface ChatHistoryResponse {
  messages: ChatMessage[];
}

export interface ChatResponse {
  message: ChatMessage;
  profile: ProfileSummary;
  imported: ImportedPlaylistInfo | null;
}
