/** Shapes on the map. */
import type { Feature, Polygon } from "geojson";

const EARTH_RADIUS = 6_371_000;
/** The wind map area's radius SailCast takes, in meters. */
export const MIN_RADIUS = 2_000;
export const MAX_RADIUS = 50_000;
const METERS_PER_MILE = 1609.344;

/**
 * A longitude between -180° and 180°. A map that shows the world more than
 * once gives places on its other copies as, say, -220° for 140° E.
 */
export function wrapLongitude(longitude: number): number {
  if (longitude >= -180 && longitude < 180) return longitude;
  return ((((longitude + 180) % 360) + 360) % 360) - 180 + 0;
}

/** The radius (m) a slider in kilometers or miles stands for, within what SailCast takes. */
export function sliderRadius(value: number, miles: boolean): number {
  const meters = Math.round(value * (miles ? METERS_PER_MILE : 1000));
  return Math.min(MAX_RADIUS, Math.max(MIN_RADIUS, meters));
}

/** A circle around a point, as a GeoJSON polygon. */
export function circle(
  latitude: number,
  longitude: number,
  meters: number,
  steps = 64,
): Feature<Polygon> {
  const lat = (latitude * Math.PI) / 180;
  const lon = (longitude * Math.PI) / 180;
  const angular = meters / EARTH_RADIUS;
  const ring: [number, number][] = [];
  for (let step = 0; step <= steps; step++) {
    const bearing = (step / steps) * 2 * Math.PI;
    const lat2 = Math.asin(
      Math.sin(lat) * Math.cos(angular) + Math.cos(lat) * Math.sin(angular) * Math.cos(bearing),
    );
    const lon2 =
      lon +
      Math.atan2(
        Math.sin(bearing) * Math.sin(angular) * Math.cos(lat),
        Math.cos(angular) - Math.sin(lat) * Math.sin(lat2),
      );
    ring.push([(lon2 * 180) / Math.PI, (lat2 * 180) / Math.PI]);
  }
  return { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [ring] } };
}

type Point = "N" | "S" | "E" | "W";
type Token = number | Point;

/** The letters for north, east, south and west in the user's language. */
export interface CompassLetters {
  n: string;
  e: string;
  s: string;
  w: string;
}

/** Each letter that names a compass point: N, S, E and W, then the language's own. */
function pointLetters(compass?: CompassLetters): Map<string, Point> {
  const letters = new Map<string, Point>([
    ["N", "N"],
    ["S", "S"],
    ["E", "E"],
    ["W", "W"],
  ]);
  for (const [key, letter] of Object.entries(compass ?? {})) {
    // The language's letter wins: Czech writes S for north, as SailCast shows it.
    const own = letter.trim().toUpperCase();
    if (own && !/[\d.,;:'"°\s-]/.test(own)) letters.set(own, key.toUpperCase() as Point);
  }
  return letters;
}

/**
 * A position typed as text, as [latitude, longitude], or null if it isn't
 * one. It takes decimal degrees ("32.71, -117.23"), degrees and minutes or
 * degrees, minutes and seconds ("32°42.6′N 117°13.8′W", "32 42 36 N 117 13
 * 48 W"), with N, S, E and W (or the language's own letters, such as O for
 * west in French) before or after each, and decimal commas between
 * semicolons or spaces ("32,71; -117,23").
 */
export function parseCoordinates(text: string, compass?: CompassLetters): [number, number] | null {
  let value = text
    .trim()
    .toUpperCase()
    .replace(/[′’‘`´]/g, "'")
    .replace(/[″”“]/g, '"')
    .replace(/º/g, "°");
  if (!value.includes(".")) value = value.replace(/(\d),(\d)/g, "$1.$2");
  const points = pointLetters(compass);
  const names = [...points.keys()]
    .sort((a, b) => b.length - a.length)
    .map((letter) => letter.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const pattern = new RegExp(`(${names.join("|")})|(-?\\d+(?:\\.\\d+)?)|([^\\s,;°'":])`, "gu");
  const tokens: Token[] = [];
  for (const match of value.matchAll(pattern)) {
    if (match[3] !== undefined) return null;
    tokens.push(match[1] ? points.get(match[1])! : Number(match[2]));
  }
  const letters = tokens.filter((token) => typeof token === "string");
  let groups: { numbers: number[]; letter?: Token }[];
  if (letters.length === 2) {
    groups = [];
    const before = typeof tokens[0] === "string";
    let group: { numbers: number[]; letter?: Token } = { numbers: [] };
    for (const token of tokens) {
      if (typeof token === "number") {
        group.numbers.push(token);
      } else if (before) {
        if (group.numbers.length || group.letter) groups.push(group);
        group = { numbers: [], letter: token };
      } else {
        group.letter = token;
        groups.push(group);
        group = { numbers: [] };
      }
    }
    if (before) groups.push(group);
    else if (group.numbers.length) return null;
  } else if (letters.length === 0) {
    const numbers = tokens as number[];
    const each = numbers.length / 2;
    if (![1, 2, 3].includes(each)) return null;
    groups = [{ numbers: numbers.slice(0, each) }, { numbers: numbers.slice(each) }];
  } else {
    return null;
  }
  if (groups.length !== 2) return null;
  const degrees = groups.map(angle);
  if (degrees.some((item) => item === null)) return null;
  let [latitude, longitude] = degrees as [number, number];
  const [first, second] = groups.map((group) => group.letter);
  if (first || second) {
    const northSouth = (letter?: Token) => letter === "N" || letter === "S";
    if (northSouth(first) === northSouth(second)) return null;
    if (!northSouth(first)) [latitude, longitude] = [longitude, latitude];
  }
  if (Math.abs(latitude) > 90 || Math.abs(longitude) > 180) return null;
  return [latitude, longitude];
}

/** Degrees from degrees, minutes and seconds, south and west below zero. */
function angle(group: { numbers: number[]; letter?: Token }): number | null {
  const [degrees, minutes = 0, seconds = 0] = group.numbers;
  const count = group.numbers.length;
  if (count < 1 || count > 3) return null;
  // Only the last part may have a fraction, and only degrees a sign.
  const parts = group.numbers.slice(0, -1);
  if (parts.some((part) => !Number.isInteger(part))) return null;
  if (minutes < 0 || minutes >= 60 || seconds < 0 || seconds >= 60) return null;
  const size = Math.abs(degrees) + minutes / 60 + seconds / 3600;
  const negative =
    degrees < 0 || Object.is(degrees, -0) || group.letter === "S" || group.letter === "W";
  return negative ? -size : size;
}
