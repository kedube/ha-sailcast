/** What the views need from the panel: its data, formatting and actions. */
import type { TemplateResult } from "lit";

import type { Api } from "./api";
import { ms, type Formatter } from "./format";
import type { Translate } from "./text";
import type {
  Boat,
  Briefing,
  BriefingPick,
  Day,
  DayHours,
  Forecast,
  HomeAssistant,
  PlannedList,
  PlannedSail,
  SailCastConfig,
  Sailor,
  Spot,
  Window,
} from "./types";

export interface Actions {
  /** Open the day view on a day of the week. */
  openDay(index: number): void;
  /** Add a window to a calendar, or show it if it's in one already. */
  openWindow(day: number, window: number): void;
  /** Show a planned sail: its forecast now, and taking it out. */
  openPlanned(sail: PlannedSail): void;
  openAuto(sailor: string): void;
  /** Change the sailor's hours on a day of the week, for that date only. */
  openHours(index: number): void;
  /** Go back to the sailor's usual hours on a day of the week. */
  resetHours(index: number): void;
  editSpot(id?: string): void;
  editSailor(id?: string): void;
  editBoat(id?: string): void;
  setCalendar(entityId: string): void;
  showTip(target: Element, content: TemplateResult | string): void;
  showTipAt(x: number, y: number, content: TemplateResult | string): void;
  hideTip(): void;
  /** Say briefly that something happened. */
  toast(message: string): void;
  /** Ask the AI for a new briefing, if the forecast changed since the last. */
  writeBriefing(): void;
  /** Show a window the AI picked: its spot and boat, on its day. */
  openPick(pick: BriefingPick): void;
}

export interface Ctx {
  hass: HomeAssistant;
  api: Api;
  fmt: Formatter;
  t: Translate;
  config: SailCastConfig;
  /** The selected sailor's week, once it's loaded. */
  forecast?: Forecast;
  planned?: PlannedList;
  spot?: Spot;
  sailor?: Sailor;
  boat?: Boat;
  /** The day the day view shows, as an index into the week. */
  day: number;
  admin: boolean;
  /** The calendar windows go into unless someone picks another. */
  calendar?: string;
  /** The sailor's AI briefing, with AI on: null if there's none yet. */
  briefing?: Briefing | null;
  /** Whether the AI is writing a briefing, and why the last one failed. */
  briefingBusy: boolean;
  briefingError?: string;
  act: Actions;
}

/** Return the planned sail that overlaps a window for this boat at this spot. */
export function plannedFor(ctx: Ctx, window: Window): PlannedSail | undefined {
  return ctx.forecast?.planned.find(
    (sail) =>
      sail.boat === ctx.boat?.id &&
      sail.spot === ctx.spot?.id &&
      ms(sail.start) < ms(window.end) &&
      ms(sail.end) > ms(window.start),
  );
}

/** Return whether a day is today, at the spot. */
export function isToday(ctx: Ctx, day: Day): boolean {
  return ctx.forecast?.days[0]?.date === day.date;
}

/** Name a day with its date, such as "Saturday, Nov 7" or "Today, Nov 3". */
export function dayAndDate(ctx: Ctx, day: Day): string {
  return ctx.t("week.day_date", {
    day: isToday(ctx, day) ? ctx.t("week.today") : ctx.fmt.weekday(day.date, "long"),
    date: ctx.fmt.shortDate(day.date),
  });
}

/**
 * Whether the user can change a sailor's hours and plan their sails: an
 * administrator any sailor's, and anyone else the sailor linked to them.
 */
export function canActFor(ctx: Ctx, sailor: Sailor | undefined = ctx.sailor): boolean {
  const user = sailor?.user;
  return ctx.admin || (!!user && user === ctx.hass.user?.id);
}

/**
 * Whether the user can take a planned sail out of its calendar, or stop
 * watching it: they can act for its sailor, and change its calendar. The
 * calendars SailCast lists are the ones the user can change; an
 * administrator can change any, even one that's gone.
 */
export function canRemove(ctx: Ctx, sail: PlannedSail): boolean {
  if (ctx.admin) return true;
  const sailor = ctx.config.sailors.find((item) => item.id === sail.sailor);
  return (
    !!sailor &&
    canActFor(ctx, sailor) &&
    ctx.config.calendars.some((item) => item.entity_id === sail.calendar)
  );
}

/**
 * What the user can do with a sailor's automatic adding: an administrator
 * can change all of it, and the sailor's own user, while it's on, can put
 * back days they took out. Null when they can only read its summary.
 */
export function autoAccess(ctx: Ctx, sailor: Sailor): "change" | "skipped" | null {
  if (ctx.admin) return "change";
  return sailor.auto_calendar && canActFor(ctx, sailor) ? "skipped" : null;
}

/**
 * Where a date is in the week, for the day view. A date that has passed, as
 * after midnight, gives the week's first day.
 */
export function dayIndex(days: readonly Day[], date: string | undefined): number {
  return Math.max(
    0,
    days.findIndex((day) => day.date === date),
  );
}

/** Whether a day's hours are the whole day: one stretch without times, or none. */
export function allDay(hours: DayHours): boolean {
  return hours.every((stretch) => !stretch.start && !stretch.end);
}

/**
 * Stretches of hours in words, such as "5 PM to sunset" or "9 AM to 11 AM,
 * 3 PM to 7 PM". A missing time reads as `start` or `end`, such as sunrise
 * and sunset, or midnight in a boat with lights.
 */
export function stretchesText(
  ctx: Ctx,
  date: string,
  hours: DayHours,
  start: string,
  end: string,
): string {
  const { t, fmt } = ctx;
  const time = (value: string | null, fallback: string): string =>
    value
      ? fmt.hourOf(date, Number(value.slice(0, 2)) + Number(value.slice(3, 5)) / 60)
      : t(fallback);
  return hours
    .map((stretch) =>
      t("hours.span", { start: time(stretch.start, start), end: time(stretch.end, end) }),
    )
    .join(t("advice.list_separator"));
}

/**
 * A day's hours in words, such as "5 PM to sunset", "9 AM to 11 AM, 3 PM to
 * 7 PM", "Sunrise to sunset" or "Not sailing". In a boat with lights, a
 * missing time is no limit.
 */
export function hoursText(ctx: Ctx, date: string, hours: DayHours | null, lights: boolean): string {
  const { t } = ctx;
  if (!hours) return t("week.not_sailing");
  if (allDay(hours)) return t(lights ? "hours.any_time" : "hours.daylight");
  return lights
    ? stretchesText(ctx, date, hours, "hours.midnight", "hours.midnight")
    : stretchesText(ctx, date, hours, "settings.sunrise", "settings.sunset");
}
