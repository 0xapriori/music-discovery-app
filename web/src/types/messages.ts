import type { RecommendationsData, TasteProfile } from "./models";

// --- Server → Client ---

export interface SessionStartedMsg {
  type: "session_started";
  session_id: string;
  resumed_user: string | null;
}

export interface TextChunkMsg {
  type: "text_chunk";
  text: string;
}

export interface ResponseCompleteMsg {
  type: "response_complete";
}

export interface StatusMsg {
  type: "status";
  phase: string;
  step: string;
  message: string;
}

export interface RecommendationsMsg {
  type: "recommendations";
  data: RecommendationsData;
}

export interface ProfileUpdateMsg {
  type: "profile_update";
  profile: TasteProfile;
}

export interface ErrorMsg {
  type: "error";
  message: string;
  recoverable: boolean;
}

export type ServerMessage =
  | SessionStartedMsg
  | TextChunkMsg
  | ResponseCompleteMsg
  | StatusMsg
  | RecommendationsMsg
  | ProfileUpdateMsg
  | ErrorMsg;

// --- Client → Server ---

export interface UserMessagePayload {
  type: "user_message";
  text: string;
}

export interface CommandPayload {
  type: "command";
  command: "new" | "save" | "profile" | "add" | "help";
  args?: string;
}

export type ClientMessage = UserMessagePayload | CommandPayload;

// --- Display messages ---

export type MessageRole = "user" | "agent" | "system";

export interface DisplayMessage {
  id: string;
  role: MessageRole;
  text: string;
  timestamp: number;
}

// --- Discovery phase tracking ---

export type DiscoveryStep = "web-discovery" | "analyzing" | "writing";

export interface DiscoveryPhase {
  currentStep: DiscoveryStep;
  completedSteps: DiscoveryStep[];
}
