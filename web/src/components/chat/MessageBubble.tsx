import Markdown from "react-markdown";
import type { DisplayMessage } from "../../types/messages";

interface MessageBubbleProps {
  message: DisplayMessage;
}

export function MessageBubble({ message }: MessageBubbleProps) {
  if (message.role === "system") {
    return (
      <div className="flex justify-center my-2">
        <span className="text-xs text-gray-400 dark:text-gray-500">
          {message.text}
        </span>
      </div>
    );
  }

  const isUser = message.role === "user";

  return (
    <div className={`flex ${isUser ? "justify-end" : "justify-start"} mb-3`}>
      <div
        className={`max-w-[85%] px-4 py-3 text-[15px] leading-relaxed ${
          isUser
            ? "bg-brand-500 text-white rounded-xl rounded-br-sm"
            : "bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100 rounded-xl rounded-bl-sm"
        }`}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap">{message.text}</p>
        ) : (
          <div className="prose prose-sm dark:prose-invert max-w-none prose-p:my-1.5 prose-headings:my-2 prose-ul:my-1.5 prose-li:my-0.5">
            <Markdown>{message.text}</Markdown>
          </div>
        )}
      </div>
    </div>
  );
}

interface StreamingBubbleProps {
  text: string;
}

export function StreamingBubble({ text }: StreamingBubbleProps) {
  return (
    <div className="flex justify-start mb-3">
      <div className="max-w-[85%] px-4 py-3 text-[15px] leading-relaxed bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100 rounded-xl rounded-bl-sm">
        {text ? (
          <div className="prose prose-sm dark:prose-invert max-w-none prose-p:my-1.5 streaming-cursor">
            <Markdown>{text}</Markdown>
          </div>
        ) : (
          <span className="inline-flex gap-1">
            <span className="w-2 h-2 rounded-full bg-gray-400 pulse-dot" />
            <span className="w-2 h-2 rounded-full bg-gray-400 pulse-dot" style={{ animationDelay: "0.3s" }} />
            <span className="w-2 h-2 rounded-full bg-gray-400 pulse-dot" style={{ animationDelay: "0.6s" }} />
          </span>
        )}
      </div>
    </div>
  );
}
