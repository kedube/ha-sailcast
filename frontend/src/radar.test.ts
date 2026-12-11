import { describe, expect, it } from "vitest";

import { IEM_LATEST, latestRadar, RAINVIEWER_MAPS, radarProvider } from "./radar";

function replies(bodies: Record<string, unknown>): (url: string) => Promise<Response> {
  return async (url) =>
    url in bodies
      ? new Response(JSON.stringify(bodies[url]), { status: 200 })
      : new Response("", { status: 404 });
}

describe("radarProvider", () => {
  it("uses NEXRAD in and near the lower 48 states, RainViewer elsewhere", () => {
    expect(radarProvider(32.7, -117.2)).toBe("iem");
    expect(radarProvider(47.6, -122.3)).toBe("iem");
    expect(radarProvider(21.3, -157.9)).toBe("rainviewer");
    expect(radarProvider(52.4, 4.9)).toBe("rainviewer");
    expect(radarProvider(53.5, -63.6)).toBe("rainviewer");
  });
});

describe("latestRadar", () => {
  it("names the mosaic's newest picture, so its tiles keep", async () => {
    const frame = await latestRadar(
      32.7,
      -117.2,
      replies({ [IEM_LATEST]: { meta: { product: "N0Q", valid: "2026-11-02T22:30:00Z" } } }),
    );
    expect(frame).toMatchObject({
      provider: "iem",
      time: "2026-11-02T22:30:00.000Z",
      maxzoom: 12,
    });
    expect(frame.tiles).toBe(
      "https://mesonet.agron.iastate.edu/c/tile.py/1.0.0/ridge::USCOMP-N0Q-202611022230/{z}/{x}/{y}.png",
    );
    expect(frame.credit).toContain("Iowa Environmental Mesonet");
  });

  it("takes RainViewer's newest past picture, to zoom 7", async () => {
    const frame = await latestRadar(
      52.4,
      4.9,
      replies({
        [RAINVIEWER_MAPS]: {
          host: "https://tilecache.rainviewer.com",
          radar: {
            past: [
              { time: 1793657400, path: "/v2/radar/older" },
              { time: 1793658000, path: "/v2/radar/newest" },
            ],
            nowcast: [],
          },
        },
      }),
    );
    expect(frame).toEqual({
      provider: "rainviewer",
      time: "2026-11-02T22:20:00.000Z",
      tiles: "https://tilecache.rainviewer.com/v2/radar/newest/256/{z}/{x}/{y}/2/1_1.png",
      maxzoom: 7,
      credit: expect.stringContaining("Weather data by"),
    });
  });

  it("fails without a picture", async () => {
    await expect(latestRadar(32.7, -117.2, replies({}))).rejects.toThrow("HTTP 404");
    await expect(
      latestRadar(52.4, 4.9, replies({ [RAINVIEWER_MAPS]: { radar: { past: [] } } })),
    ).rejects.toThrow("No radar picture");
    await expect(
      latestRadar(32.7, -117.2, replies({ [IEM_LATEST]: { meta: {} } })),
    ).rejects.toThrow("No radar picture");
  });
});
