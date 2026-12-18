/**
 * The SailCast dashboard card: today's score and rating for a sailor's boat
 * at a spot, and the next good window, from the same forecast as the panel.
 * A tap opens the panel. It follows the Home Assistant theme and the user's
 * language, and reads the forecast again whenever SailCast's results change.
 *
 * sailcast-card.ts loads this module the first time a dashboard shows a card.
 */
import { css, html, LitElement, nothing, type PropertyValues, type TemplateResult } from "lit";

import { Api } from "./api";
import { band, Formatter, localTime } from "./format";
import { arrow, ring } from "./glyphs";
import { loadLanguage, localize } from "./localize";
import { styles } from "./styles";
import { compass, currentFact, reasonsText, type Translate } from "./text";
import { PALETTES, THEME_VARIABLES } from "./theme";
import type { Day, Forecast, HomeAssistant, Preferences, SailCastConfig, SizeClass } from "./types";

export interface CardConfig {
  type: string;
  spot?: string;
  sailor?: string;
  boat?: string;
}

const PANEL = "/sailcast/week";
// SailCast tells open cards about new results; wait a moment for the rest.
const REFRESH_DELAY = 500;

function languageOf(hass: HomeAssistant | undefined): string {
  return hass?.locale?.language ?? hass?.language ?? "en";
}

function message(err: unknown): string {
  return typeof err === "object" && err && "message" in err ? String(err.message) : String(err);
}

/** Starts a line with a capital: some languages write weekdays in lower case. */
function upperFirst(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The card's choice, else the user's in the panel, else the first there is. */
export function choose(
  config: CardConfig,
  settings: SailCastConfig,
  preferences: Preferences,
): { spot?: string; sailor?: string; boat?: string } {
  const pick = <T extends { id: string }>(items: T[], ...ids: (string | undefined)[]) =>
    ids.map((id) => items.find((item) => item.id === id)).find(Boolean) ?? items[0];
  const spot = pick(settings.spots, config.spot, preferences.spot);
  const sailor = pick(settings.sailors, config.sailor, preferences.sailor);
  const boats = sailor?.boats ?? [];
  const boat = [config.boat, preferences.boat].find((id) => id && boats.includes(id)) ?? boats[0];
  return { spot: spot?.id, sailor: sailor?.id, boat };
}

export class SailCastCardView extends LitElement {
  static override properties = {
    hass: { attribute: false },
    config: { attribute: false },
    settings: { state: true },
    forecast: { state: true },
    error: { state: true },
  };

  declare hass?: HomeAssistant;
  declare config: CardConfig;
  declare settings?: SailCastConfig;
  declare forecast?: Forecast;
  declare error?: string;

  private api?: Api;
  private preferences: Preferences = {};
  private unsubscribe?: Promise<() => Promise<void>>;
  private timer = 0;
  private language?: string;
  private mode?: string;
  private wanted = "";

  override connectedCallback(): void {
    super.connectedCallback();
    if (this.hass && !this.api) void this.start();
  }

  override disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearTimeout(this.timer);
    void this.unsubscribe?.then((unsubscribe) => unsubscribe()).catch(() => undefined);
    this.unsubscribe = undefined;
    this.api = undefined;
  }

  protected override willUpdate(changed: PropertyValues<this>): void {
    if (!this.hass) return;
    if (changed.has("hass") && !this.api && this.isConnected) void this.start();
    else if (changed.has("config") && this.api) void this.load();
    const language = languageOf(this.hass);
    if (this.api && language !== this.language) {
      this.language = language;
      void loadLanguage(language)
        .catch(() => false)
        .then(() => this.requestUpdate());
    }
    this.applyPalette();
  }

  /** Home Assistant's colors, with SailCast's own for whatever a theme leaves out. */
  private applyPalette(): void {
    const mode = this.hass?.themes?.darkMode ? "night" : "day";
    if (mode === this.mode) return;
    this.mode = mode;
    for (const [name, value] of Object.entries(PALETTES[mode])) {
      const variable = THEME_VARIABLES[name];
      this.style.setProperty(`--sc-${name}`, variable ? `var(--${variable}, ${value})` : value);
    }
  }

  private async start(): Promise<void> {
    const hass = this.hass!;
    this.api = new Api(hass.connection);
    this.language = languageOf(hass);
    this.unsubscribe = this.api.subscribe(() => {
      window.clearTimeout(this.timer);
      this.timer = window.setTimeout(() => void this.load(), REFRESH_DELAY);
    });
    try {
      [this.preferences] = await Promise.all([
        this.api.preferences(),
        loadLanguage(this.language).catch(() => false),
      ]);
    } catch {
      this.preferences = {};
    }
    await this.load();
  }

  private async load(): Promise<void> {
    const api = this.api;
    if (!api) return;
    try {
      const settings = await api.config();
      const { spot, sailor, boat } = choose(this.config, settings, this.preferences);
      this.settings = settings;
      if (!spot || !sailor) {
        this.forecast = undefined;
        this.error = undefined;
        return;
      }
      const wanted = `${spot}|${sailor}|${boat}`;
      this.wanted = wanted;
      const forecast = await api.forecast(spot, sailor, boat);
      if (this.wanted !== wanted) return;
      this.forecast = forecast;
      this.error = undefined;
    } catch (err) {
      this.forecast = undefined;
      this.error = message(err);
    }
  }

  private t: Translate = (key, values) => localize(languageOf(this.hass), key, values);

  private open(event: Event): void {
    event.preventDefault();
    history.pushState(null, "", PANEL);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  protected override render(): TemplateResult {
    const t = this.t;
    const forecast = this.forecast;
    const settings = this.settings;
    let body: TemplateResult;
    if (this.error) {
      body = html`<p class="muted">${t("card.failed", { message: this.error })}</p>`;
    } else if (settings && (!settings.spots.length || !settings.sailors.length)) {
      body = html`<p class="muted">${t("card.set_up")}</p>`;
    } else if (!forecast || !this.hass) {
      body = html`<p class="muted">${t("card.loading")}</p>`;
    } else {
      body = this.week(forecast, new Formatter(this.hass));
    }
    return html`<ha-card>
      <a class="card-link" href=${PANEL} @click=${this.open}>${body}</a>
    </ha-card>`;
  }

  private week(forecast: Forecast, fmt: Formatter): TemplateResult {
    const t = this.t;
    const settings = this.settings;
    const spot = settings?.spots.find((item) => item.id === forecast.spot);
    const sailor = settings?.sailors.find((item) => item.id === forecast.sailor);
    const boat = settings?.boats.find((item) => item.id === forecast.boat);
    const today = forecast.days.find((day) => day.date === localTime(forecast.now, fmt.zone).date);
    const next = forecast.days.flatMap((day) => day.windows.map((window) => ({ day, window })))[0];
    return html`<div class="head">
        <span class="spot">${spot?.name ?? forecast.spot}</span>
        <span class="small">${[sailor?.name, boat?.name].filter(Boolean).join(" · ")}</span>
      </div>
      <div class="c-row">
        ${ring(today?.score ?? null)}
        <div>
          <span class="eyebrow">${t("week.today")}</span>
          ${today ? this.todayText(today, boat?.size_class, fmt) : html`<div>${t("day.over")}</div>`}
        </div>
      </div>
      <div class="c-row">
        ${next ? ring(next.window.score) : ring(null)}
        <div>
          <span class="eyebrow">${t("card.next")}</span>
          ${
            next
              ? html`<div class="strong">
                    ${
                      next.day.date === today?.date
                        ? t("card.when_today", {
                            span: fmt.span(next.window.start, next.window.end),
                          })
                        : upperFirst(
                            t("card.when", {
                              day: fmt.weekday(next.day.date, "long"),
                              span: fmt.span(next.window.start, next.window.end),
                            }),
                          )
                    }
                  </div>
                  <div class="small">
                    ${t(`band.${band(next.window.score)}`)}
                    ${
                      next.window.wind_low !== null && next.window.wind_high !== null
                        ? html` · ${arrow(next.window.direction ?? 0, 12)}
                          ${compass(t, next.window.direction ?? 0)}
                          ${fmt.range(next.window.wind_low, next.window.wind_high)}
                          ${t("unit.knots_short")}`
                        : nothing
                    }
                    ${
                      next.window.gust !== null
                        ? html` · ${t("week.gusts", { gust: fmt.number(next.window.gust) })}`
                        : nothing
                    }
                    ${next.window.current ? ` · ${currentFact(fmt, t, next.window.current)}` : nothing}
                  </div>`
              : html`<div class="strong">${t("week.no_window")}</div>`
          }
        </div>
      </div>`;
  }

  /** Today's score, and the rating for the boat's size, as the day view gives it. */
  private todayText(day: Day, size: SizeClass | undefined, fmt: Formatter): TemplateResult {
    const t = this.t;
    if (day.over) return html`<div>${t("day.over")}</div>`;
    const rating = size ? day.sizes[size] : undefined;
    const score =
      day.score === null
        ? nothing
        : html`<div class="strong">${t(`band.${band(day.score)}`)}</div>`;
    if (!rating) return html`${score}`;
    const why = reasonsText(fmt, t, rating.reasons);
    // The chip says the best; the words say the rest.
    const text =
      rating.best !== rating.worst
        ? t("card.changes", {
            worst: t(`level.${rating.worst}`),
            time: fmt.clock(rating.worst_at),
            why,
          })
        : rating.worst === "good"
          ? t("day.size_within")
          : t("card.all_day", { why });
    return html`${score}
      <div class="small">
        <span class="chip lvl-${rating.best}">${t(`level.${rating.best}`)}</span> ${text}
      </div>`;
  }

  static override styles = [
    styles,
    css`
      :host {
        display: block;
        height: 100%;
      }
      ha-card {
        height: 100%;
        overflow: hidden;
      }
      .card-link {
        display: grid;
        gap: 12px;
        height: 100%;
        padding: 14px 16px;
        color: var(--sc-fg);
        text-decoration: none;
      }
      .head {
        display: grid;
        gap: 2px;
      }
      .spot {
        font-size: 16px;
        font-weight: 600;
      }
      .c-row {
        display: grid;
        grid-template-columns: 40px minmax(0, 1fr);
        align-items: center;
        gap: 12px;
      }
      .c-row .ring {
        width: 40px;
        height: 40px;
      }
      .strong {
        font-weight: 600;
      }
      .small svg {
        vertical-align: -2px;
      }
      .muted {
        margin: 0;
      }
    `,
  ];
}

/** The card's editor in the dashboard: the spot, sailor and boat, each optional. */
export class SailCastCardEditor extends LitElement {
  static override properties = {
    hass: { attribute: false },
    config: { state: true },
    settings: { state: true },
  };

  declare hass?: HomeAssistant;
  declare config: CardConfig;
  declare settings?: SailCastConfig;
  private asked = false;

  setConfig(config: CardConfig): void {
    this.config = config;
  }

  protected override willUpdate(): void {
    if (this.hass && !this.asked) {
      this.asked = true;
      void Promise.all([
        new Api(this.hass.connection).config(),
        loadLanguage(languageOf(this.hass)).catch(() => false),
      ])
        .then(([settings]) => (this.settings = settings))
        .catch(() => (this.asked = false));
    }
  }

  private t: Translate = (key, values) => localize(languageOf(this.hass), key, values);

  protected override render(): TemplateResult {
    const settings = this.settings;
    if (!this.hass || !settings) return html``;
    const sailor = settings.sailors.find((item) => item.id === this.config.sailor);
    const boats = settings.boats.filter((boat) => !sailor || sailor.boats.includes(boat.id));
    const options = (items: { id: string; name: string }[]) => ({
      select: {
        mode: "dropdown",
        options: items.map((item) => ({ value: item.id, label: item.name })),
      },
    });
    const schema = [
      { name: "spot", selector: options(settings.spots) },
      { name: "sailor", selector: options(settings.sailors) },
      { name: "boat", selector: options(boats) },
    ];
    return html`<ha-form
      .hass=${this.hass}
      .data=${this.config}
      .schema=${schema}
      .computeLabel=${(field: { name: string }) => this.t(`pickers.${field.name}`)}
      .computeHelper=${() => this.t("card.default")}
      @value-changed=${this.changed}
    ></ha-form>`;
  }

  private changed(event: CustomEvent<{ value: CardConfig }>): void {
    event.stopPropagation();
    const config: CardConfig = { type: this.config.type };
    for (const key of ["spot", "sailor", "boat"] as const) {
      const value = event.detail.value[key];
      if (value) config[key] = value;
    }
    this.config = config;
    this.dispatchEvent(
      new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }),
    );
  }
}

for (const [tag, element] of [
  ["sailcast-card-view", SailCastCardView],
  ["sailcast-card-editor", SailCastCardEditor],
] as const) {
  if (!customElements.get(tag)) customElements.define(tag, element);
}
