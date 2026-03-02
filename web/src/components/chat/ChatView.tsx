import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useChat } from "../../hooks/useChat";
import { Header } from "../layout/Header";
import { CommandPalette } from "../commands/CommandPalette";
import { InputBar } from "./InputBar";
import { MessageBubble, StreamingBubble } from "./MessageBubble";
import { ThinkingIndicator } from "./ThinkingIndicator";
import { RecommendationCard } from "./RecommendationCard";

export function ChatView() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const resumeUser = searchParams.get("resume");

  const {
    state,
    connectionStatus,
    sendMessage,
    sendCommand,
    retry,
  } = useChat({ resumeUser, enabled: true });

  const [commandsOpen, setCommandsOpen] = useState(false);
  const [showScrollFab, setShowScrollFab] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const isAutoScrolling = useRef(true);

  // Auto-scroll to bottom on new content
  const scrollToBottom = useCallback(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, []);

  useEffect(() => {
    if (isAutoScrolling.current) {
      scrollToBottom();
    }
  }, [state.messages, state.currentStreamText, scrollToBottom]);

  // Sync recommendations and profile to sessionStorage for Results/Profile views
  useEffect(() => {
    if (state.recommendations) {
      sessionStorage.setItem("recommendations", JSON.stringify(state.recommendations));
    }
    if (state.sessionSummary) {
      sessionStorage.setItem("sessionSummary", state.sessionSummary);
    }
  }, [state.recommendations, state.sessionSummary]);

  useEffect(() => {
    if (state.profile) {
      sessionStorage.setItem("profile", JSON.stringify(state.profile));
    }
  }, [state.profile]);

  const handleScroll = () => {
    if (!scrollRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = scrollRef.current;
    const atBottom = scrollHeight - scrollTop - clientHeight < 60;
    isAutoScrolling.current = atBottom;
    setShowScrollFab(!atBottom);
  };

  const handleCommand = (command: string, args?: string) => {
    if (command === "profile") {
      navigate("/profile");
      return;
    }
    sendCommand({
      type: "command",
      command: command as "new" | "save" | "profile" | "add" | "help",
      args,
    });
  };

  const handleBack = () => {
    navigate("/");
  };

  const profileButton = state.profile ? (
    <button
      onClick={() => navigate("/profile")}
      className="w-10 h-10 flex items-center justify-center rounded-lg hover:bg-gray-100 dark:hover:bg-gray-800"
      aria-label="View profile"
    >
      <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
        <path strokeLinecap="round" strokeLinejoin="round" d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z" />
      </svg>
    </button>
  ) : undefined;

  return (
    <>
      <Header
        title="Music Discovery"
        onBack={handleBack}
        rightAction={profileButton}
      />

      {/* Connection banners */}
      {connectionStatus === "connecting" && (
        <div className="bg-yellow-50 dark:bg-yellow-900/20 text-yellow-700 dark:text-yellow-300 text-sm text-center py-1.5 px-4">
          Connecting...
        </div>
      )}
      {connectionStatus === "disconnected" && (
        <div className="bg-yellow-50 dark:bg-yellow-900/20 text-yellow-700 dark:text-yellow-300 text-sm text-center py-1.5 px-4">
          Connection lost. Reconnecting...
        </div>
      )}
      {connectionStatus === "error" && (
        <div className="bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-300 text-sm text-center py-1.5 px-4 flex items-center justify-center gap-2">
          Connection lost.
          <button onClick={retry} className="underline font-medium">
            Retry
          </button>
        </div>
      )}

      {/* Message list */}
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto px-3 py-4"
      >
        {/* Welcome message when no messages yet */}
        {state.messages.length === 0 && !state.isAgentStreaming && connectionStatus === "connected" && !resumeUser && (
          <div className="flex justify-start mb-3">
            <div className="max-w-[85%] px-4 py-3 text-[15px] leading-relaxed bg-gray-100 dark:bg-gray-800 rounded-xl rounded-bl-sm">
              <p>
                Hello! I'd love to learn about your taste in music so I can find
                new artists for you. What are some artists you've been really
                into lately, and what draws you to them?
              </p>
            </div>
          </div>
        )}

        {state.messages.map((msg) => (
          <MessageBubble key={msg.id} message={msg} />
        ))}

        {/* Streaming response */}
        {state.isAgentStreaming && (
          <>
            <StreamingBubble text={state.currentStreamText} />
            {state.discoveryPhase && (
              <ThinkingIndicator phase={state.discoveryPhase} />
            )}
          </>
        )}

        {/* Inline recommendation cards */}
        {state.recommendations && state.recommendations.length > 0 && (
          <div className="my-4">
            {state.recommendations.map((rec, i) => (
              <RecommendationCard key={i} recommendation={rec} />
            ))}
            <button
              onClick={() => navigate("/results")}
              className="mx-4 mt-3 w-[calc(100%-2rem)] py-3 rounded-xl border-2 border-brand-500 text-brand-500 font-medium text-sm hover:bg-brand-50 dark:hover:bg-brand-500/10 transition-colors"
            >
              View All Recommendations ({state.recommendations.length} artists)
            </button>
          </div>
        )}
      </div>

      {/* Scroll to bottom FAB */}
      {showScrollFab && (
        <button
          onClick={scrollToBottom}
          className="scroll-fab"
          aria-label="Scroll to bottom"
        >
          <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
            <path strokeLinecap="round" strokeLinejoin="round" d="M19 14l-7 7m0 0l-7-7m7 7V3" />
          </svg>
        </button>
      )}

      <InputBar
        onSend={sendMessage}
        onCommandOpen={() => setCommandsOpen(true)}
        disabled={state.isAgentStreaming}
        onNewSession={() => navigate("/chat")}
      />

      <CommandPalette
        open={commandsOpen}
        onClose={() => setCommandsOpen(false)}
        onCommand={handleCommand}
      />
    </>
  );
}
