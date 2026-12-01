import { describe, expect, it } from "vitest";

import { circle, sliderRadius, wrapLongitude } from "./geo";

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
