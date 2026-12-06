import { useState } from "react";

// Plain die-cut sleeve colours for records whose cover we do not have.
const SLEEVES = [
  { bg: "#2E5A4C", fg: "#F2F1EA" }, // bottle green
  { bg: "#6B2A2A", fg: "#F4E9E2" }, // oxblood
  { bg: "#22344F", fg: "#E8EDF4" }, // ink blue
  { bg: "#B8862B", fg: "#1E1A10" }, // ochre
  { bg: "#4A4F55", fg: "#EEF0F2" }, // slate
  { bg: "#C9C3B6", fg: "#1E1C18" }, // kraft
];

function hash(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return Math.abs(h);
}

export function coverAlt(artist: string, album: string | null): string {
  return album ? `Cover of ${album} by ${artist}` : `${artist}, cover art`;
}

interface CoverProps {
  url: string | null;
  artist: string;
  album: string | null;
  size: "large" | "small";
  className?: string;
}

export function Cover({ url, artist, album, size, className = "" }: CoverProps) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const showImage = !!url && failedUrl !== url;
  const sleeve = SLEEVES[hash(artist) % SLEEVES.length];
  const alt = coverAlt(artist, album);

  return (
    <div className={`relative aspect-square overflow-hidden ${className}`} style={{ background: sleeve.bg }}>
      {!showImage || !loaded ? <Sleeve artist={artist} album={album} size={size} colors={sleeve} labelled={!showImage} /> : null}
      {showImage ? (
        <img
          src={url!}
          alt={alt}
          loading={size === "small" ? "lazy" : "eager"}
          decoding="async"
          referrerPolicy="no-referrer"
          onLoad={() => setLoaded(true)}
          onError={() => setFailedUrl(url)}
          className={`absolute inset-0 h-full w-full object-cover transition-opacity duration-300 ${loaded ? "opacity-100" : "opacity-0"}`}
        />
      ) : null}
    </div>
  );
}

function Sleeve({
  artist,
  album,
  size,
  colors,
  labelled,
}: {
  artist: string;
  album: string | null;
  size: "large" | "small";
  colors: { bg: string; fg: string };
  /** Only the visible fallback is announced; while an image loads it stays hidden. */
  labelled: boolean;
}) {
  const a11y = labelled ? { role: "img", "aria-label": coverAlt(artist, album) } : { "aria-hidden": true };
  return (
    <div {...a11y} className="absolute inset-0" style={{ color: colors.fg }}>
      {size === "large" ? (
        <div className="absolute left-5 right-5 top-5">
          <p className="font-serif text-[1.65rem] font-semibold leading-[1.1] [overflow-wrap:anywhere]">{artist}</p>
          {album ? <p className="mt-1.5 font-serif text-base italic leading-snug opacity-80">{album}</p> : null}
        </div>
      ) : null}
      {/* die-cut hole showing the record label */}
      <svg
        viewBox="0 0 100 100"
        className={`absolute ${size === "large" ? "bottom-[-18%] right-[-18%] w-[78%]" : "inset-[18%] w-[64%]"}`}
        aria-hidden="true"
      >
        <circle cx="50" cy="50" r="49" fill="rgba(0,0,0,0.28)" />
        <circle cx="50" cy="50" r="46" fill="#121212" />
        <g fill="none" stroke="#ffffff" strokeOpacity="0.1">
          <circle cx="50" cy="50" r="40" />
          <circle cx="50" cy="50" r="34" />
          <circle cx="50" cy="50" r="28" />
        </g>
        <circle cx="50" cy="50" r="17" fill={colors.fg} />
        <circle cx="50" cy="50" r="2.5" fill="#121212" />
      </svg>
    </div>
  );
}
