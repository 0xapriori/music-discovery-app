import { useCallback, useReducer, useRef } from "react";
import type {
  ClientMessage,
  DiscoveryPhase,
  DiscoveryStep,
  DisplayMessage,
  ServerMessage,
} from "../types/messages";
import type { Recommendation, TasteProfile } from "../types/models";
import { useWebSocket, type ConnectionStatus } from "./useWebSocket";

interface ChatState {
  sessionId: string | null;
  messages: DisplayMessage[];
  isAgentStreaming: boolean;
  currentStreamText: string;
  discoveryPhase: DiscoveryPhase | null;
  recommendations: Recommendation[] | null;
  sessionSummary: string | null;
  profile: TasteProfile | null;
}

type ChatAction =
  | { type: "session_started"; sessionId: string }
  | { type: "user_message"; text: string }
  | { type: "text_chunk"; text: string }
  | { type: "response_complete" }
  | { type: "status_update"; phase: string; step: string }
  | { type: "recommendations"; recommendations: Recommendation[]; summary: string }
  | { type: "profile_update"; profile: TasteProfile }
  | { type: "system_message"; text: string }
  | { type: "error"; message: string }
  | { type: "reset" };

let messageIdCounter = 0;
function nextId(): string {
  return `msg-${++messageIdCounter}`;
}

function chatReducer(state: ChatState, action: ChatAction): ChatState {
  switch (action.type) {
    case "session_started":
      return { ...state, sessionId: action.sessionId };

    case "user_message":
      return {
        ...state,
        messages: [
          ...state.messages,
          {
            id: nextId(),
            role: "user",
            text: action.text,
            timestamp: Date.now(),
          },
        ],
        isAgentStreaming: true,
        currentStreamText: "",
        discoveryPhase: null,
      };

    case "text_chunk":
      return {
        ...state,
        currentStreamText: state.currentStreamText + action.text,
      };

    case "response_complete": {
      const newMessages = [...state.messages];
      if (state.currentStreamText) {
        newMessages.push({
          id: nextId(),
          role: "agent",
          text: state.currentStreamText,
          timestamp: Date.now(),
        });
      }
      return {
        ...state,
        messages: newMessages,
        isAgentStreaming: false,
        currentStreamText: "",
        discoveryPhase: null,
      };
    }

    case "status_update": {
      const stepOrder: DiscoveryStep[] = [
        "web-discovery",
        "analyzing",
        "writing",
      ];
      const currentStep = action.step as DiscoveryStep;
      const currentIdx = stepOrder.indexOf(currentStep);
      const completedSteps = stepOrder.slice(0, Math.max(0, currentIdx));
      return {
        ...state,
        discoveryPhase: { currentStep, completedSteps },
      };
    }

    case "recommendations":
      return {
        ...state,
        recommendations: action.recommendations,
        sessionSummary: action.summary,
      };

    case "profile_update":
      return { ...state, profile: action.profile };

    case "system_message":
      return {
        ...state,
        messages: [
          ...state.messages,
          {
            id: nextId(),
            role: "system",
            text: action.text,
            timestamp: Date.now(),
          },
        ],
      };

    case "error":
      return {
        ...state,
        messages: [
          ...state.messages,
          {
            id: nextId(),
            role: "system",
            text: action.message,
            timestamp: Date.now(),
          },
        ],
        isAgentStreaming: false,
      };

    case "reset":
      return initialState;

    default:
      return state;
  }
}

const initialState: ChatState = {
  sessionId: null,
  messages: [],
  isAgentStreaming: false,
  currentStreamText: "",
  discoveryPhase: null,
  recommendations: null,
  sessionSummary: null,
  profile: null,
};

interface UseChatOptions {
  resumeUser?: string | null;
  enabled?: boolean;
}

export interface ChatHandle {
  state: ChatState;
  connectionStatus: ConnectionStatus;
  sendMessage: (text: string) => void;
  sendCommand: (command: ClientMessage) => void;
  retry: () => void;
  disconnect: () => void;
}

export function useChat({ resumeUser, enabled = true }: UseChatOptions): ChatHandle {
  const [state, dispatch] = useReducer(chatReducer, initialState);

  // Buffer for chunk batching
  const chunkBufferRef = useRef("");
  const rafRef = useRef<number | null>(null);

  const flushChunks = useCallback(() => {
    if (chunkBufferRef.current) {
      const text = chunkBufferRef.current;
      chunkBufferRef.current = "";
      dispatch({ type: "text_chunk", text });
    }
    rafRef.current = null;
  }, []);

  const onMessage = useCallback(
    (msg: ServerMessage) => {
      switch (msg.type) {
        case "session_started":
          dispatch({ type: "session_started", sessionId: msg.session_id });
          break;

        case "text_chunk":
          // Buffer chunks, flush at ~50ms via rAF
          chunkBufferRef.current += msg.text;
          if (rafRef.current === null) {
            rafRef.current = requestAnimationFrame(flushChunks);
          }
          break;

        case "response_complete":
          // Flush any remaining buffered text first
          if (chunkBufferRef.current) {
            flushChunks();
          }
          if (rafRef.current !== null) {
            cancelAnimationFrame(rafRef.current);
            rafRef.current = null;
          }
          dispatch({ type: "response_complete" });
          break;

        case "status":
          dispatch({
            type: "status_update",
            phase: msg.phase,
            step: msg.step,
          });
          break;

        case "recommendations":
          dispatch({
            type: "recommendations",
            recommendations: msg.data.recommendations,
            summary: msg.data.session_summary,
          });
          break;

        case "profile_update":
          dispatch({ type: "profile_update", profile: msg.profile });
          break;

        case "error":
          dispatch({ type: "error", message: msg.message });
          break;
      }
    },
    [flushChunks]
  );

  const { status, send, disconnect, retry } = useWebSocket({
    onMessage,
    resumeUser,
    enabled,
  });

  const sendMessage = useCallback(
    (text: string) => {
      dispatch({ type: "user_message", text });
      send({ type: "user_message", text });
    },
    [send]
  );

  const sendCommand = useCallback(
    (msg: ClientMessage) => {
      send(msg);
    },
    [send]
  );

  return {
    state,
    connectionStatus: status,
    sendMessage,
    sendCommand,
    retry,
    disconnect,
  };
}
