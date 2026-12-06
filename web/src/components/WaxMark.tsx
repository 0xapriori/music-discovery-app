/** The Wax record mark: a disc with grooves and an off-colour label. Same drawing as public/icon.svg. */
export function WaxMark({ size = 28, className = "", spinning = false }: { size?: number; className?: string; spinning?: boolean }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      className={`${className} ${spinning ? "wax-spin" : ""}`}
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="32" cy="32" r="31" fill="#15181A" stroke="rgb(var(--line))" strokeWidth="1" />
      <g fill="none" stroke="#E3E5E1" strokeOpacity="0.2" strokeWidth="1">
        <circle cx="32" cy="32" r="26" />
        <circle cx="32" cy="32" r="22" />
        <circle cx="32" cy="32" r="18" />
      </g>
      <circle cx="32" cy="32" r="11.5" fill="rgb(var(--sticker))" />
      {/* a notch in the label so rotation reads */}
      <path d="M32 20.5 A11.5 11.5 0 0 1 43.5 32 L32 32 Z" fill="#2E5A4C" />
      <circle cx="32" cy="32" r="2.2" fill="#E3E5E1" />
    </svg>
  );
}
