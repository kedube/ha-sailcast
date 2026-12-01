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
