import { describe, expect, it } from "vitest";

import { Formatter, KM_PER_MILE } from "./format";
import { localize } from "./localize";
import {
  adviceText,
  ageText,
  currentFact,
  currentOver,
  currentSentences,
  datumText,
  distanceText,
  eventText,
  reasonsText,
  reasonText,
  savedSourceText,
  sourceText,
  trendText,
} from "./text";
import type { Advice, HomeAssistant, Hour, Reason } from "./types";

function formatter(units: "us" | "metric"): Formatter {
  return new Formatter({
    language: "en",
    locale: { language: "en", time_format: "language" },
    config: {
      latitude: 32.7,
      longitude: -117.2,
      time_zone: "America/Los_Angeles",
      unit_system:
        units === "us" ? { length: "mi", temperature: "°F" } : { length: "km", temperature: "°C" },
    },
    connection: {} as HomeAssistant["connection"],
  });
}

const t = (key: string, values?: Record<string, string | number>) => localize("en", key, values);
const us = formatter("us");
const metric = formatter("metric");

function reason(key: string, values: Reason["values"] = {}, extra: Partial<Reason> = {}): Reason {
  return { key, level: "caution", values, modifier: false, ...extra };
}

function advice(key: string, values: Record<string, unknown> = {}): Advice {
  return { key, icon: "", values, hot: false };
}

describe("reasonText", () => {
  it("writes each reason in the user's units", () => {
    expect(reasonText(us, t, reason("waves", { height: 1.38 }))).toBe("waves 4.5 ft");
    expect(reasonText(metric, t, reason("waves", { height: 1.38 }))).toBe("waves 1.4 m");
    expect(reasonText(us, t, reason("gusts", { gust: 22.6 }))).toBe("gusts 23 kt");
    expect(reasonText(us, t, reason("visibility", { visibility: 1500 }))).toBe("visibility 0.8 nm");
    expect(reasonText(us, t, reason("visibility_measured", { visibility: 600 }))).toBe(
      "visibility 0.3 nm, measured nearby",
    );
    expect(reasonText(us, t, reason("wind_chill", { temperature: -2 }))).toBe("wind chill 28 °F");
    expect(reasonText(us, t, reason("warning", { event: "Gale Warning" }))).toBe("Gale Warning");
    expect(reasonText(us, t, reason("thunderstorms"))).toBe("thunderstorms forecast");
  });

  it("shows a decimal when rounding would hide that the limit is passed", () => {
    expect(reasonText(us, t, reason("wind_over_limit", { wind: 10.4, limit: 10 }))).toBe(
      "wind 10.4 kt, over your 10 kt limit",
    );
    expect(reasonText(us, t, reason("wind_over_limit", { wind: 12.6, limit: 10 }))).toBe(
      "wind 13 kt, over your 10 kt limit",
    );
  });

  it("says how far away lightning struck, and that the waves aren't known", () => {
    const asked: [string, Record<string, string | number> | undefined][] = [];
    const record = (key: string, values?: Record<string, string | number>) => {
      if (key.startsWith("reason.")) asked.push([key, values]);
      return t(key, values);
    };
    reasonText(us, record, reason("lightning", { distance: 9.7 }));
    reasonText(metric, record, reason("lightning", { distance: 9.7 }));
    reasonText(us, record, reason("lightning"));
    reasonText(us, record, reason("waves_unknown"));
    expect(asked).toEqual([
      ["reason.lightning", { distance: "6 mi" }],
      ["reason.lightning", { distance: "10 km" }],
      ["reason.lightning", {}],
      ["reason.waves_unknown", undefined],
    ]);
  });
});

describe("distanceText", () => {
  it("gives a distance in km in the user's units, as the lightning hint does", () => {
    expect(distanceText(us, t, 10 * KM_PER_MILE)).toBe("10 mi");
    expect(distanceText(metric, t, 10 * KM_PER_MILE)).toBe("16 km");
    expect(
      t("spot.lightning_hint", { distance: distanceText(metric, t, 10 * KM_PER_MILE) }),
    ).toContain("A strike within 16 km makes every hour dangerous");
  });
});

describe("reasonsText", () => {
  it("says what set the rating, then what made it worse, at most three", () => {
    const reasons = [
      reason("waves", { height: 1.4 }, { level: "not_recommended" }),
      reason("gusts", { gust: 23 }),
      reason("gusty", { spread: 11 }, { level: "good", modifier: true }),
    ];
    expect(reasonsText(us, t, reasons)).toBe("waves 4.6 ft, gusty, 11 kt over the mean");
    expect(reasonsText(us, t, [])).toBe("");
  });
});

describe("adviceText", () => {
  it("writes the day's wind with its trend", () => {
    expect(
      adviceText(
        us,
        t,
        advice("wind", { direction: 270, low: 8, high: 12, gust: 16, trend: "building" }),
      ),
    ).toBe("W 8–12 kt, building through the day, gusts to 16 kt.");
    expect(
      adviceText(us, t, advice("wind", { direction: 45, low: 6, high: 6, gust: 9, trend: null })),
    ).toBe("NE 6 kt, gusts to 9 kt.");
  });

  it("says when the wind is past the sailor's limit", () => {
    expect(
      adviceText(
        us,
        t,
        advice("over_limit", {
          limit: 10,
          start: "2026-11-07T21:00:00Z",
          end: "2026-11-07T23:00:00Z",
        }),
      ),
    ).toBe("Wind above your 10 kt limit between 1 PM and 3 PM.");
  });

  it("lists the tides in daylight", () => {
    expect(
      adviceText(
        us,
        t,
        advice("tides", {
          events: [
            { time: "2026-11-07T17:33:00Z", height: 0.94, high: true },
            { time: "2026-11-07T23:41:00Z", height: 0.12, high: false },
          ],
        }),
      ),
    ).toBe("High tide 9:33 AM (3.1 ft), low tide 3:41 PM (0.4 ft).");
  });

  it("explains what an official warning means for the boat", () => {
    expect(
      adviceText(
        us,
        t,
        advice("warning_not_recommended", {
          event: "Small Craft Advisory",
          size: "small_keelboat",
        }),
      ),
    ).toBe("Small Craft Advisory in effect. Not a day for a small keelboat, whatever your skill.");
  });

  it("writes the water and rain in the user's units", () => {
    expect(adviceText(metric, t, advice("water", { temperature: 17.8 }))).toBe("Water 18 °C.");
    expect(adviceText(us, t, advice("rain_visibility", { chance: 60, visibility: 2500 }))).toBe(
      "Rain likely (60%), with visibility down to 1.3 nm.",
    );
  });
});

describe("eventText", () => {
  it("names MeteoAlarm's warnings in the user's language", () => {
    expect(eventText(t, "Yellow coastal event warning")).toBe("Yellow coastal event warning");
    expect(eventText(t, "Orange snow ice warning")).toBe("Orange snow and ice warning");
    expect(reasonText(us, t, reason("warning", { event: "Red wind warning" }))).toBe(
      "Red wind warning",
    );
    const german = (key: string, values?: Record<string, string | number>) =>
      key === "meteoalarm.yellow"
        ? `Gelbe Warnung: ${values?.kind}`
        : key === "meteoalarm.kind.wind"
          ? "Wind"
          : key;
    expect(eventText(german, "Yellow wind warning")).toBe("Gelbe Warnung: Wind");
  });

  it("keeps other services' names, and kinds it doesn't know", () => {
    expect(eventText(t, "Small Craft Advisory")).toBe("Small Craft Advisory");
    expect(eventText(t, "Yellow avalanche risk warning")).toBe("Yellow avalanche risk warning");
  });
});

describe("readings", () => {
  const now = "2026-11-02T22:36:00+00:00";

  it("says how long ago something was read", () => {
    expect(ageText(t, now, "2026-11-02T22:36:20+00:00")).toBe("just now");
    expect(ageText(t, now, "2026-11-02T21:51:00+00:00")).toBe("45 min ago");
    expect(ageText(t, now, "2026-11-02T19:10:00+00:00")).toBe("3 h ago");
  });

  it("names who read it", () => {
    expect(sourceText(t, "buoy", "46258")).toBe("Buoy 46258");
    expect(sourceText(t, "airport", "KSAN")).toBe("Airport KSAN");
    expect(sourceText(t, "sensors", null)).toBe("Your sensors");
  });
});

describe("sources", () => {
  it("shows a station's code, but not a regional or pin source's ID", () => {
    expect(savedSourceText("9410170", "SAN DIEGO")).toBe("SAN DIEGO (9410170)");
    expect(savedSourceText("PCT0056_1", null)).toBe("PCT0056");
    expect(savedSourceText("rws:harlingen.waddenzee", "Harlingen, Waddenzee")).toBe(
      "Harlingen, Waddenzee",
    );
    expect(savedSourceText("worldtides", "WorldTides at the pin")).toBe("WorldTides at the pin");
    expect(savedSourceText("model", null)).toBe("model");
  });

  it("names a tide datum, or shows one it doesn't know", () => {
    expect(datumText(t, "CD")).toBe("chart datum");
    expect(datumText(t, null)).toBe("mean lower low water");
    expect(datumText(t, "NN2000")).toBe("NN2000");
  });
});

describe("trendText", () => {
  it("says how the wind and its direction are set to change", () => {
    expect(trendText(us, t, { hours: 6, wind: [7.8, 2], direction: [300, 39] })).toBe(
      "Easing 6 kt over the next 6 hours, veering WNW to NE.",
    );
    expect(trendText(us, t, { hours: 6, wind: [8, 12.2], direction: [250, 200] })).toBe(
      "Building 4 kt over the next 6 hours, backing WSW to SSW.",
    );
    expect(trendText(us, t, { hours: 6, wind: [8, 9], direction: [350, 5] })).toBe(
      "Steady over the next 6 hours, direction holding N.",
    );
    expect(trendText(us, t, { hours: 6, wind: [8, 9], direction: [null, 5] })).toBe(
      "Steady over the next 6 hours.",
    );
    expect(trendText(us, t, null)).toBeNull();
  });
});

/** An hour from 1 PM in San Diego onwards, with a current. */
function currentHour(index: number, values: Partial<Hour>): Hour {
  return {
    time: new Date(Date.parse("2026-11-07T21:00:00Z") + index * 3_600_000).toISOString(),
    current: null,
    current_direction: null,
    current_source: null,
    against_current: false,
    ...values,
  } as Hour;
}

describe("currentOver", () => {
  const hours = [
    currentHour(0, { current: -1.36, current_direction: 265, current_source: "noaa" }),
    currentHour(1, {
      current: -0.4,
      current_direction: 265,
      current_source: "noaa",
      against_current: true,
    }),
    currentHour(2, { current: 0.8, current_direction: 85, current_source: "noaa" }),
    currentHour(3, { current: 1.9, current_direction: 85, current_source: "noaa" }),
  ];
  const events = [
    { time: "2026-11-07T20:00:00Z", speed: -1.5 },
    { time: "2026-11-07T22:40:00Z", speed: 0 },
    { time: "2026-11-08T03:00:00Z", speed: 2.1 },
  ];

  it("gives the current at its strongest in the hours it overlaps, as the backend does", () => {
    expect(currentOver(hours, events, "2026-11-07T21:00:00Z", "2026-11-07T23:00:00Z")).toEqual({
      source: "noaa",
      flow: "ebb",
      strongest: 1.36,
      direction: 265,
      turns: ["2026-11-07T22:40:00Z"],
      against: true,
    });
    expect(currentOver(hours, events, "2026-11-07T22:30:00Z", "2026-11-08T01:00:00Z")?.flow).toBe(
      "flood",
    );
    expect(currentOver(hours, events, "2026-11-08T03:00:00Z", "2026-11-08T05:00:00Z")).toBeNull();
  });

  it("says the ocean model's current has no flood or ebb", () => {
    const model = [
      currentHour(0, { current: 0.6, current_direction: 135, current_source: "model" }),
    ];
    expect(currentOver(model, [], "2026-11-07T21:00:00Z", "2026-11-07T22:00:00Z")?.flow).toBe(
      "current",
    );
  });
});

describe("currentFact and currentSentences", () => {
  const ebb = {
    source: "noaa" as const,
    flow: "ebb" as const,
    strongest: 1.36,
    direction: 265,
    turns: ["2026-11-08T00:53:00Z"],
    against: true,
  };
  const model = {
    source: "model" as const,
    flow: "current" as const,
    strongest: 0.5,
    direction: 135,
    turns: [],
    against: false,
  };

  it("puts a window's current in a few words", () => {
    expect(currentFact(us, t, ebb)).toBe("Ebb to 1.4 kt · slack 4:53 PM · wind against it");
    expect(currentFact(us, t, model)).toBe("Current to 0.5 kt toward SE (rough)");
  });

  it("writes the sentences the calendar event gets", () => {
    expect(currentSentences(us, t, ebb)).toEqual([
      "Current: ebb up to 1.4 kt.",
      "Slack water 4:53 PM.",
      "Wind against the current: expect steeper chop.",
    ]);
    expect(currentSentences(us, t, model)).toEqual([
      "Current: up to 0.5 kt toward SE, from the ocean model, which is rough.",
    ]);
    expect(currentSentences(us, t, null)).toEqual([]);
  });

  it("names wind against the model's current without a flood or ebb", () => {
    expect(reasonText(us, t, reason("wind_against_current", { current: 1.62 }))).toBe(
      "wind against the current (1.6 kt)",
    );
    expect(
      adviceText(
        us,
        t,
        advice("against_current", {
          flow: "current",
          start: "2026-11-07T21:00:00Z",
          end: "2026-11-07T23:00:00Z",
        }),
      ),
    ).toBe("Wind against the current around 1 PM–3 PM: expect steeper chop.");
  });
});
