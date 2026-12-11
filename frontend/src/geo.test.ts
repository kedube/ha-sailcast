import { describe, expect, it } from "vitest";

import { circle, parseCoordinates, sliderRadius, wrapLongitude } from "./geo";

describe("circle", () => {
  it("draws a closed ring the given distance from its center", () => {
    const ring = circle(32.7, -117.2, 10_000).geometry.coordinates[0];
    expect(ring).toHaveLength(65);
    expect(ring[0]).toEqual(ring[64]);
    // The first point is due north: 10 km is about 0.09° of latitude.
    expect(ring[0][1] - 32.7).toBeCloseTo(0.0899, 3);
    expect(ring[0][0]).toBeCloseTo(-117.2, 6);
  });
});

describe("wrapLongitude", () => {
  it("brings places on the map's other copies of the world back between -180° and 180°", () => {
    // Tokyo, panned to westward from California.
    expect(wrapLongitude(-220.3)).toBeCloseTo(139.7, 6);
    expect(wrapLongitude(400)).toBeCloseTo(40, 6);
    expect(wrapLongitude(-117.2)).toBe(-117.2);
    expect(wrapLongitude(180)).toBe(-180);
    expect(Object.is(wrapLongitude(-360), 0)).toBe(true);
  });
});

describe("sliderRadius", () => {
  it("keeps the radius within what SailCast takes", () => {
    expect(sliderRadius(15, false)).toBe(15_000);
    // One mile is less than the 2 km SailCast takes.
    expect(sliderRadius(1, true)).toBe(2_000);
    expect(sliderRadius(2, true)).toBe(3_219);
    expect(sliderRadius(31, true)).toBe(49_890);
    expect(sliderRadius(60, false)).toBe(50_000);
  });
});

describe("parseCoordinates", () => {
  const near = (text: string): [number, number] | null => {
    const found = parseCoordinates(text);
    return (
      found && [Math.round(found[0] * 10_000) / 10_000, Math.round(found[1] * 10_000) / 10_000]
    );
  };

  it("reads decimal degrees", () => {
    expect(near("32.7157, -117.1611")).toEqual([32.7157, -117.1611]);
    expect(near("32.7157 -117.1611")).toEqual([32.7157, -117.1611]);
    expect(near(" 32.7157,-117.1611 ")).toEqual([32.7157, -117.1611]);
    expect(near("32.7157° N, 117.1611° W")).toEqual([32.7157, -117.1611]);
    expect(near("S 33.86 E 151.21")).toEqual([-33.86, 151.21]);
  });

  it("reads degrees and minutes, and degrees, minutes and seconds", () => {
    expect(near("32°42.942'N 117°09.666'W")).toEqual([32.7157, -117.1611]);
    expect(near(`32°42'56.5"N 117°09'40.0"W`)).toEqual([32.7157, -117.1611]);
    expect(near("32° 42′ 56.5″ N, 117° 9′ 40″ W")).toEqual([32.7157, -117.1611]);
    expect(near("N32 42 56.5 W117 9 40")).toEqual([32.7157, -117.1611]);
    expect(near("32 42.942 -117 9.666")).toEqual([32.7157, -117.1611]);
    // Longitude first, when the letters say so.
    expect(near("117°09.666'W 32°42.942'N")).toEqual([32.7157, -117.1611]);
  });

  it("reads decimal commas", () => {
    expect(near("32,7157; -117,1611")).toEqual([32.7157, -117.1611]);
    expect(near("32,7157 -117,1611")).toEqual([32.7157, -117.1611]);
  });

  it("reads the language's own compass letters, as SailCast writes them", () => {
    const french = { n: "N", e: "E", s: "S", w: "O" };
    expect(near("32,7157° N, 117,1611° O")).toBeNull();
    const found = parseCoordinates("32°42.942'N 117°09.666'o", french);
    expect(found?.map((value) => Math.round(value * 10_000) / 10_000)).toEqual([
      32.7157, -117.1611,
    ]);
    expect(parseCoordinates("32,7157° N, 117,1611° O", french)).toEqual([32.7157, -117.1611]);
    // German's O is east, and W still west.
    const german = { n: "N", e: "O", s: "S", w: "W" };
    expect(parseCoordinates("54.32 N 10.14 O", german)).toEqual([54.32, 10.14]);
    expect(parseCoordinates("54.32 N 10.14 W", german)).toEqual([54.32, -10.14]);
    // Czech writes S for north and J for south.
    const czech = { n: "S", e: "V", s: "J", w: "Z" };
    expect(parseCoordinates("50,08° S, 14,42° V", czech)).toEqual([50.08, 14.42]);
    expect(parseCoordinates("33.86 J 151.21 V", czech)).toEqual([-33.86, 151.21]);
    expect(parseCoordinates("с 59.94 в 30.31", { n: "С", e: "В", s: "Ю", w: "З" })).toEqual([
      59.94, 30.31,
    ]);
    expect(parseCoordinates("北 31.23 东 121.47", { n: "北", e: "东", s: "南", w: "西" })).toEqual([
      31.23, 121.47,
    ]);
  });

  it("isn't fooled by names or nonsense", () => {
    expect(parseCoordinates("Shelter Island")).toBeNull();
    expect(parseCoordinates("Pier 39")).toBeNull();
    expect(parseCoordinates("32.7")).toBeNull();
    expect(parseCoordinates("95, 10")).toBeNull();
    expect(parseCoordinates("10, 190")).toBeNull();
    expect(parseCoordinates("32°75'N 117°W")).toBeNull();
    expect(parseCoordinates("32.5°10'N 117°W")).toBeNull();
    expect(parseCoordinates("32 N 117 N")).toBeNull();
    expect(parseCoordinates("1 2 3")).toBeNull();
  });
});
