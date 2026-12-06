export const MIN_ARTISTS = 3;
export const MAX_ARTISTS = 15;
export const MAX_NAME_LENGTH = 200;

/** Split typed or pasted text into artist names: commas, semicolons and new lines separate names. */
export function splitArtistInput(text: string): string[] {
  return text
    .split(/[,;\n\r\t]+/)
    .map((s) => s.replace(/\s+/g, " ").trim())
    .filter((s) => s.length > 0)
    .map((s) => s.slice(0, MAX_NAME_LENGTH));
}

export const artistKey = (name: string) => name.trim().toLocaleLowerCase();

export interface MergeResult {
  artists: string[];
  /** Names skipped because they were already in the list (case-insensitive). */
  duplicates: string[];
  /** Names skipped because the list was full. */
  overflow: string[];
}

/** Add names to a list, keeping order, ignoring case-insensitive duplicates and capping at `max`. */
export function mergeArtists(existing: string[], incoming: string[], max = MAX_ARTISTS): MergeResult {
  const artists = [...existing];
  const seen = new Set(existing.map(artistKey));
  const duplicates: string[] = [];
  const overflow: string[] = [];
  for (const name of incoming) {
    const key = artistKey(name);
    if (!key) continue;
    if (seen.has(key)) {
      duplicates.push(name);
      continue;
    }
    if (artists.length >= max) {
      overflow.push(name);
      continue;
    }
    seen.add(key);
    artists.push(name);
  }
  return { artists, duplicates, overflow };
}
