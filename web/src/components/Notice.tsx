import type { ReactNode } from "react";

/** A full-width message block for errors and empty states, with an optional action. */
export function Notice({
  title,
  children,
  action,
  tone = "plain",
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  tone?: "plain" | "error";
}) {
  return (
    <div role={tone === "error" ? "alert" : undefined} className="rounded-[1.25rem] border border-line bg-card px-5 py-6">
      <h2 className={`font-serif text-[1.375rem] font-semibold leading-tight ${tone === "error" ? "text-alert" : ""}`}>{title}</h2>
      {children ? <div className="mt-2 text-[0.9375rem] leading-relaxed text-muted">{children}</div> : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}
