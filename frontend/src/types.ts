/** The parts of Home Assistant's `hass` object the panel uses. */
export interface HomeAssistant {
  language: string;
  locale?: {
    language?: string;
    number_format?: string;
    time_format?: string;
  };
  themes?: { darkMode?: boolean };
  user?: { id: string; is_admin: boolean; name?: string };
  config: {
    latitude: number;
    longitude: number;
    time_zone: string;
    unit_system: { length: string; temperature: string };
  };
  states?: Record<string, EntityState>;
  connection: Connection;
}

export interface EntityState {
  entity_id: string;
  state: string;
  attributes: { friendly_name?: string; device_class?: string; [key: string]: unknown };
}

export interface Connection {
  sendMessagePromise<T>(message: Record<string, unknown>): Promise<T>;
  subscribeMessage<T>(
    callback: (message: T) => void,
    subscribe: Record<string, unknown>,
  ): Promise<() => Promise<void>>;
  /** "ready" comes after the connection is back from being lost. */
  addEventListener?(event: "ready", callback: () => void): void;
  removeEventListener?(event: "ready", callback: () => void): void;
}

/** A safety rating, from best to worst. */
export type Level = "good" | "caution" | "not_recommended" | "dangerous";
export type SizeClass = "dinghy" | "small_keelboat" | "cruiser" | "large_cruiser";
export type Skill = "beginner" | "intermediate" | "advanced";
export type WaterType = "open_coast" | "bay" | "river" | "lake";
export type Theme = "auto" | "day" | "night";
export type View = "week" | "day" | "map" | "settings";
export type SourceKey = "tide_station" | "current_station" | "marine_zone" | "buoy" | "airport";
/** Your own sensors: readings, and a lightning sensor's distance to the latest strike. */
export type SensorKey =
  "wind" | "gust" | "wind_direction" | "temperature" | "water_temperature" | "lightning";
export type ReadingKind = "sensors" | "buoy" | "airport";
/** Where an hour's waves come from: the ocean model, the model from a sheltered direction, or worked out from the fetch. */
export type WaveSource = "model" | "sheltered" | "estimate";
/** Who a spot's currents come from: a NOAA station, or the ocean model's rough currents. */
export type CurrentSource = "noaa" | "model";
/** Who a spot's tides come from. "model" is the ocean model's rough sea level. */
export type TideProvider = "noaa" | "chs" | "rws" | "kartverket" | "worldtides" | "model";
/** Who a spot's official warnings come from. */
export type WarningProvider = "nws" | "eccc" | "meteoalarm";

export interface Spot {
  id: string;
  name: string;
  latitude: number;
  longitude: number;
  /** Meters. */
  radius: number;
  water_type: WaterType;
  offshore: string[];
  exposed: string[];
  tide_station: string | null;
  current_station: string | null;
  marine_zone: string | null;
  buoy: string | null;
  airport: string | null;
  sensors: Partial<Record<SensorKey, string>>;
  /** The open water upwind set by hand, in km, overriding the shoreline. */
  fetch: number | null;
  source_names: Partial<Record<SourceKey, string>>;
  /** Where the buoy and airport are. */
  source_points: Partial<Record<"buoy" | "airport", [number, number]>>;
  /** Local knowledge for the AI, such as when the sea breeze fills in. */
  notes: string;
  /** The least depth on the way out at chart datum, in meters; below zero where it dries. */
  depth: number | null;
}

export interface Boat {
  id: string;
  name: string;
  size_class: SizeClass;
  /** Meters. */
  length: number;
  /** Navigation lights: the boat can sail after dark. */
  lights: boolean;
  /** Meters below the water, or null if not set. */
  draft: number | null;
}

export interface Comfort {
  /** Knots. */
  ideal_low: number | null;
  ideal_high: number | null;
  /** °C. */
  coldest: number | null;
  rain: "avoid" | "some" | "any";
}

export interface AutoCalendar {
  calendar: string;
  days: string[];
  min_score: number;
  ahead: number;
  spots: string[];
}

/**
 * One stretch of a day a sailor can sail in, as times such as "17:00:00". A
 * missing start or end means sunrise or sunset, or any hour in a boat with
 * lights.
 */
export interface Stretch {
  start: string | null;
  end: string | null;
}

/**
 * When a sailor can sail on a day: one stretch or more, earliest first, such
 * as 9 AM to 11 AM and 3 PM to 7 PM.
 */
export type DayHours = Stretch[];

export interface Sailor {
  id: string;
  name: string;
  skill: Skill;
  /** Boat IDs, the usual boat first. */
  boats: string[];
  /** Their hours on each day of the week they sail, by key such as "sat". */
  week: Partial<Record<string, DayHours>>;
  user: string | null;
  comfort: Comfort;
  auto_calendar: AutoCalendar | null;
}

export interface Limits {
  wind: [number, number];
  gust: [number, number];
  /** Meters. */
  wave: [number, number, number];
  ideal_wind: [number, number];
}

export interface CalendarInfo {
  entity_id: string;
  name: string;
  /** The integration it comes from, such as Local calendar. */
  via: string;
  update: boolean;
  delete: boolean;
}

/** The reply to `sailcast/config`. */
export interface SailCastConfig {
  spots: Spot[];
  boats: Boat[];
  sailors: Sailor[];
  limits: Record<SizeClass, Limits>;
  skills: Record<Skill, number | null>;
  calendars: CalendarInfo[];
  users: { id: string; name: string }[];
  /** Whether the AI briefing is turned on, with AI Task set up. */
  ai: boolean;
}

/** A place found by name for the spot editor, from OpenStreetMap through Photon. */
export interface Place {
  name: string;
  /** Where it is, such as its town, region and country. */
  detail: string;
  latitude: number;
  longitude: number;
}

export interface Preferences {
  spot?: string;
  sailor?: string;
  boat?: string;
  view?: string;
  theme?: string;
  calendar?: string;
}

export interface Reason {
  key: string;
  level: Level;
  values: Record<string, number | string>;
  modifier: boolean;
}

export interface Hour {
  time: string;
  daylight: boolean;
  available: boolean;
  wind: number;
  gust: number;
  direction: number;
  models: (number | null)[];
  temperature: number | null;
  rain_chance: number | null;
  weather_code: number | null;
  visibility: number | null;
  /** Whether the visibility was measured nearby, not forecast. */
  visibility_measured: boolean;
  wave_height: number | null;
  wave_period: number | null;
  wave_source: WaveSource | null;
  /** The ECMWF ensemble's spread: one standard deviation, in knots. */
  wind_spread: number | null;
  /** Fields that readings have nudged this hour. */
  adjusted: string[];
  water_temperature: number | null;
  tide_height: number | null;
  tide_rising: boolean | null;
  /**
   * Knots. From a NOAA station it's positive on the flood and negative on
   * the ebb; from the ocean model, which knows neither, it's the speed.
   */
  current: number | null;
  /** Where the water flows to. */
  current_direction: number | null;
  current_source: CurrentSource | null;
  /** Whether the wind blows hard against a strong current. */
  against_current: boolean;
  /**
   * The wind and gusts over the ground, as forecast, where the current is
   * known: `wind` and `gust` are then what a boat feels on the moving water.
   */
  ground_wind: number | null;
  ground_gust: number | null;
  rating: Level;
  reasons: Reason[];
  score: number | null;
  sizes: Record<SizeClass, Level>;
  warnings: string[];
}

export interface Window {
  start: string;
  end: string;
  score: number;
  hours: number;
  wind_low: number | null;
  wind_high: number | null;
  gust: number | null;
  direction: number | null;
  /** What the current does in the window, or null where it isn't known. */
  current: WindowCurrent | null;
}

/**
 * The current over some hours, at its strongest: its flow ("current" for the
 * ocean model, which knows no flood or ebb), speed in knots and where the
 * water flows to, a station's slack waters, and whether the wind blows hard
 * against it in any hour.
 */
export interface WindowCurrent {
  source: CurrentSource;
  flow: "flood" | "ebb" | "current";
  strongest: number;
  direction: number | null;
  turns: string[];
  against: boolean;
}

export interface SizeDay {
  best: Level;
  worst: Level;
  worst_at: string;
  reasons: Reason[];
}

export interface Summary {
  wind_low: number;
  wind_high: number;
  gust: number;
  direction: number;
  trend: "building" | "easing" | null;
  waves: [number, number] | null;
  temperature: [number, number] | null;
  rain_chance: number | null;
  weather_code: number | null;
  visibility: number | null;
  water_temperature: number | null;
}

export interface TideTurn {
  time: string;
  /** Meters. */
  height: number;
  high: boolean;
}

export interface Advice {
  key: string;
  icon: string;
  values: Record<string, unknown>;
  hot: boolean;
}

export interface Day {
  date: string;
  sunrise: string;
  sunset: string;
  /** True once the hours the boat can sail in are over: daylight, or the whole day with lights. */
  over: boolean;
  /** Whether the sailor is free at any of those hours still to come. */
  available: boolean;
  /** The sailor's stretches of hours that day, or null if they don't sail. */
  hours: DayHours | null;
  /** Whether those hours were set for this date, rather than the weekday's. */
  changed: boolean;
  score: number | null;
  confidence: "high" | "medium" | "low" | null;
  spread: number | null;
  windows: Window[];
  best: number | null;
  sizes: Partial<Record<SizeClass, SizeDay>>;
  summary: Summary | null;
  tides: TideTurn[];
  /** The forecaster's written forecast for the day, by language ("en", and "fr" from ECCC). */
  forecast_text: WrittenPeriod[];
  advice: Advice[];
}

/** One period of a forecaster's written marine forecast, such as "Tonight". */
export interface WrittenPeriod {
  name: Record<string, string>;
  text: Record<string, string>;
}

/** One of SailCast's windows, picked by the AI, with why. */
export interface BriefingPick {
  spot: string;
  boat: string;
  date: string;
  start: string;
  end: string;
  score: number;
  why: string;
}

/** A sailor's week, written up by the AI from SailCast's forecast. */
export interface Briefing {
  headline: string;
  summary: string;
  picks: BriefingPick[];
  /** A note for each day, by date. */
  days: Record<string, string>;
  /** When to check again and why, or empty. */
  recheck: string;
  /** When it was written. */
  made: string;
  /** False once the ratings, windows or warnings it describes have changed. */
  current: boolean;
}

export interface SailStatus {
  rating: Level | null;
  score: number | null;
  worse: boolean;
  reasons: Reason[];
}

export interface PlannedSail {
  id: string;
  sailor: string;
  boat: string;
  spot: string;
  calendar: string;
  start: string;
  end: string;
  title: string;
  auto: boolean;
  watch: boolean;
  user: string | null;
  uid: string | null;
  score: number | null;
  worse: boolean;
  status: SailStatus;
  can_delete: boolean;
}

/** How far off a forecast was on average (knots), and which way: `bias` is positive when it read high. */
export interface AccuracyScore {
  error: number;
  bias: number;
}

/** The reply to `sailcast/forecast`: a sailor's week in a boat at a spot. */
export interface Forecast {
  spot: string;
  sailor: string;
  boat: string;
  /** The boat has navigation lights, so its hours after dark count too. */
  lights: boolean;
  now: string;
  fetched: string | null;
  days: Day[];
  hours: Hour[];
  current_events: { time: string; speed: number }[];
  /**
   * Wind, gusts (knots, at 10 m) and direction measured over the past 12
   * hours, from the best source with wind readings; null without any.
   */
  measured: {
    kind: ReadingKind;
    station: string | null;
    wind: { time: string; value: number }[];
    gust: { time: string; value: number }[];
    wind_direction: { time: string; value: number }[];
  } | null;
  /** The wind and its direction now and `hours` later, from the forecast; null without both. */
  trend: {
    hours: number;
    wind: [number, number];
    direction: [number | null, number | null];
  } | null;
  /**
   * How each model's day-ahead wind, and their median, did against the
   * spot's readings over the past two weeks, by model ID; null until there
   * are enough readings. Shown only: ratings still use the median.
   */
  accuracy: {
    kind: ReadingKind;
    station: string | null;
    start: string;
    end: string;
    hours: number;
    made: string;
    median: AccuracyScore;
    models: Record<string, AccuracyScore>;
  } | null;
  /** Who wrote the marine forecast for the spot's zone or area, and when; null without one. */
  forecast_text_provider: "nws" | "eccc" | null;
  forecast_text_issued: string | null;
  /** Official warnings; `issued`, `issuer` and `details` are shown where the provider asks for them. */
  alerts: {
    event: string;
    start: string;
    end: string;
    headline: string | null;
    issued: string | null;
    issuer: string | null;
    details: string | null;
  }[];
  planned: PlannedSail[];
  sources: Record<SourceKey, { id: string; name: string | null } | null> & {
    sensors: Partial<Record<SensorKey, string>>;
  };
  /** Who the tides come from: the datum heights are above, the station a provider chose, and any notice it asks to show. */
  tide: {
    provider: TideProvider;
    datum: string | null;
    station: string | null;
    notice: string | null;
  } | null;
  /**
   * Who the warnings come from; `at_pin` for alerts at the pin rather than a
   * zone, and `services` the national weather services MeteoAlarm's come from.
   */
  warnings: { provider: WarningProvider; at_pin: boolean; services: string[] } | null;
  readings: Readings;
  adjustments: Adjustment[];
  shoreline: { on_water: boolean; measured: string } | null;
}

/** One field's freshest reading, and who read it. */
export interface Reading {
  /** Knots for wind, degrees for directions, and SI units for the rest. */
  value: number;
  time: string;
  /** For wind and gusts scaled to 10 m: the height they were measured at (m). */
  from_height?: number | null;
  kind: ReadingKind;
  station: string | null;
}

/** What's been read at a spot: each field's freshest reading, and each source's newest. */
export interface Readings {
  fields: Partial<Record<string, Reading>>;
  sources: { kind: ReadingKind; station: string | null; newest: string | null }[];
}

/** How a reading moved the forecast: by its difference from the forecast there. */
export interface Adjustment {
  field: string;
  kind: ReadingKind;
  station: string | null;
  reading: number;
  time: string;
  difference: number;
}

/** The reply to `sailcast/settings/shoreline`: how far open water reaches each way. */
export interface Shoreline {
  on_water: boolean;
  /** Kilometers, every 3° clockwise from north. */
  rays: number[];
  measured: string;
  exposed: string[];
}

export interface PlannedList {
  planned: PlannedSail[];
  skipped: Record<string, string[]>;
}

export interface SourceChoice {
  id: string;
  name: string;
  /** What a station or zone is known by, shown with its name. */
  code: string | null;
  /** Kilometers; none for sources asked about the pin itself. */
  distance: number | null;
  /** Where a station is; zones have none. */
  latitude: number | null;
  longitude: number | null;
}

export interface SourceSuggestions {
  tide_station: SourceChoice[];
  current_station: SourceChoice[];
  marine_zone: SourceChoice[];
  buoy: SourceChoice[];
  airport: SourceChoice[];
  suggested: Record<SourceKey, string | null>;
  failed: boolean;
}

/**
 * The reply to `sailcast/wind_grid`: the wind on a grid, hour by hour from
 * the hour under way. Each hour has a value per point, a row at a time from
 * the south-west corner: speeds and gusts in knots, and directions in
 * degrees the wind comes from.
 */
export interface WindGrid {
  /** What tells this grid from others: its points and when it was fetched. */
  id: string;
  fetched: string;
  /** Whether it's older than SailCast would like, because it couldn't fetch another. */
  stale: boolean;
  south: number;
  west: number;
  north: number;
  east: number;
  rows: number;
  cols: number;
  /** The spots it covers. */
  spots: string[];
  times: string[];
  speed: (number | null)[][];
  gust: (number | null)[][];
  direction: (number | null)[][];
}

/** What a map shows: its edges, in degrees. */
export interface Bounds {
  south: number;
  west: number;
  north: number;
  east: number;
}

/**
 * The reply to `sailcast/wind_view`: a grid for what the map shows, or none
 * when the map's own still serves or none can be had yet, and then how many
 * seconds to wait before asking again.
 */
export interface WindView {
  grid: WindGrid | null;
  retry: number | null;
}

/** A settings change's result: the profile's ID, or what's wrong. */
export interface SaveResult {
  profile?: string;
  errors?: Record<string, string>;
  sailor?: string;
}
