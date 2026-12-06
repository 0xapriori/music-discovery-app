import { describe, expect, it } from "vitest";
import { MAX_ARTISTS, mergeArtists, splitArtistInput } from "./artists";

describe("splitArtistInput", () => {
  it("splits on commas, semicolons and new lines and tidies spaces", () => {
    expect(splitArtistInput("Duster,  Slowdive ;Low\nCocteau   Twins\r\n, ,")).toEqual(["Duster", "Slowdive", "Low", "Cocteau Twins"]);
  });
  it("keeps names that contain other punctuation", () => {
    expect(splitArtistInput("Godspeed You! Black Emperor, AC/DC")).toEqual(["Godspeed You! Black Emperor", "AC/DC"]);
  });
  it("returns nothing for blank input", () => {
    expect(splitArtistInput("  , \n ")).toEqual([]);
  });
});

describe("mergeArtists", () => {
  it("ignores case-insensitive duplicates and keeps order", () => {
    const r = mergeArtists(["Duster"], ["slowdive", "DUSTER", "Slowdive"]);
    expect(r.artists).toEqual(["Duster", "slowdive"]);
    expect(r.duplicates).toEqual(["DUSTER", "Slowdive"]);
  });
  it("caps the list at the maximum", () => {
    const many = Array.from({ length: 20 }, (_, i) => `Artist ${i + 1}`);
    const r = mergeArtists([], many);
    expect(r.artists).toHaveLength(MAX_ARTISTS);
    expect(r.overflow).toEqual(many.slice(MAX_ARTISTS));
  });
});
