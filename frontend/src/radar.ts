/**
 * Rain radar for the wind map: the latest picture, fetched by the browser.
 *
 * In and near the lower 48 United States it's the National Weather
 * Service's NEXRAD mosaic through the Iowa Environmental Mesonet, which is in
 * the public domain and asks for credit. Elsewhere it's RainViewer's free
 * Weather Maps API: for personal use, past pictures only, at most zoom 7 (the
 * map stretches those tiles), 100 requests a minute per address, and a credit
 * with a link. Its tiles are cached for two days and each picture is
 * fetched once, so a map that stays open costs little.
 */

export type RadarProvider = "iem" | "rainviewer";

export interface RadarFrame {
  provider: RadarProvider;
  /** When the picture was taken, as an ISO time. */
  time: string;
  /** The XYZ tile URL. */
  tiles: string;
  /** The last zoom with tiles of its own; past it the map stretches them. */
  maxzoom: number;
  /** The credit the provider asks for, as HTML. */
  credit: string;
}

type Fetcher = (url: string) => Promise<Response>;

export const IEM_LATEST =
  "https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.json";
// A picture's own name, so its tiles can be cached for good.
const IEM_TILES =
  "https://mesonet.agron.iastate.edu/c/tile.py/1.0.0/ridge::USCOMP-N0Q-{stamp}/{z}/{x}/{y}.png";
export const RAINVIEWER_MAPS = "https://api.rainviewer.com/public/weather-maps.json";
// 256-pixel tiles in Universal Blue (2), the one color scheme left on the
// free API, smoothed, with snow shown.
const RAINVIEWER_TILE = "/256/{z}/{x}/{y}/2/1_1.png";
const RAINVIEWER_ZOOM = 7;
const IEM_ZOOM = 12;
/** How often a showing radar looks for a newer picture, in ms. */
export const RADAR_REFRESH = 5 * 60 * 1000;

// The NEXRAD mosaic: the lower 48 states and the radars' reach past them.
const NEXRAD = { south: 24, north: 49.5, west: -125.5, east: -66.5 };

const CREDITS: Record<RadarProvider, string> = {
  iem: 'Radar: NWS NEXRAD via <a href="https://mesonet.agron.iastate.edu/" target="_blank" rel="noopener">Iowa Environmental Mesonet</a>',
  rainviewer:
    'Weather data by <a href="https://www.rainviewer.com/" target="_blank" rel="noopener">RainViewer</a>',
};

/** Who has radar for a place. */
export function radarProvider(latitude: number, longitude: number): RadarProvider {
  const inside =
    latitude >= NEXRAD.south &&
    latitude <= NEXRAD.north &&
    longitude >= NEXRAD.west &&
    longitude <= NEXRAD.east;
  return inside ? "iem" : "rainviewer";
}

/** The newest radar picture for a place; throws if there isn't one. */
export async function latestRadar(
  latitude: number,
  longitude: number,
  fetcher: Fetcher = (url) => fetch(url),
): Promise<RadarFrame> {
  const provider = radarProvider(latitude, longitude);
  if (provider === "iem") {
    const reply = await json<{ meta?: { valid?: string } }>(fetcher, IEM_LATEST);
    const valid = reply.meta?.valid;
    const time = valid ? new Date(valid) : undefined;
    if (!time || Number.isNaN(time.getTime())) throw new Error("No radar picture");
    const stamp = time.toISOString().slice(0, 16).replace(/[-T:]/g, "");
    return {
      provider,
      time: time.toISOString(),
      tiles: IEM_TILES.replace("{stamp}", stamp),
      maxzoom: IEM_ZOOM,
      credit: CREDITS.iem,
    };
  }
  const reply = await json<{
    host?: string;
    radar?: { past?: { time: number; path: string }[] };
  }>(fetcher, RAINVIEWER_MAPS);
  const newest = reply.radar?.past?.at(-1);
  if (!reply.host || !newest) throw new Error("No radar picture");
  return {
    provider,
    time: new Date(newest.time * 1000).toISOString(),
    tiles: `${reply.host}${newest.path}${RAINVIEWER_TILE}`,
    maxzoom: RAINVIEWER_ZOOM,
    credit: CREDITS.rainviewer,
  };
}

async function json<T>(fetcher: Fetcher, url: string): Promise<T> {
  const response = await fetcher(url);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return (await response.json()) as T;
}
