/**
 * The SailCast dashboard card's loader. Home Assistant loads this small
 * module on every page, so the card shows in the dashboard's card picker; the
 * card itself, with its strings and styles, loads the first time a dashboard
 * shows one.
 *
 * In YAML: `type: custom:sailcast-card`, with optional `spot`, `sailor` and
 * `boat` IDs. Left out, each is the one the user last chose in the panel.
 */
import type { CardConfig } from "./card";
import type { HomeAssistant } from "./types";

const TAG = "sailcast-card";
type Shown = HTMLElement & { config: CardConfig; hass?: HomeAssistant };
const KEYS = ["spot", "sailor", "boat"] as const;

let loading: Promise<typeof import("./card")> | undefined;
const load = (): Promise<typeof import("./card")> => (loading ??= import("./card"));

class SailCastCard extends HTMLElement {
  private config: CardConfig = { type: `custom:${TAG}` };
  private home?: HomeAssistant;
  private shown?: Shown;

  /** Lovelace's editor for the card: pickers for the spot, sailor and boat. */
  static async getConfigElement(): Promise<HTMLElement> {
    await load();
    return document.createElement("sailcast-card-editor");
  }

  static getStubConfig(): CardConfig {
    return { type: `custom:${TAG}` };
  }

  setConfig(config: CardConfig): void {
    for (const key of KEYS) {
      const value = config[key];
      if (value !== undefined && typeof value !== "string") {
        throw new Error(`SailCast card: ${key} must be an ID, such as spot_harbor`);
      }
    }
    this.config = config;
    if (this.shown) this.shown.config = config;
  }

  set hass(hass: HomeAssistant) {
    this.home = hass;
    if (this.shown) this.shown.hass = hass;
  }

  connectedCallback(): void {
    if (this.shown) return;
    void load().then(() => {
      if (this.shown) return;
      const shown = document.createElement("sailcast-card-view") as Shown;
      shown.config = this.config;
      if (this.home) shown.hass = this.home;
      this.shown = shown;
      this.append(shown);
    });
  }

  getCardSize(): number {
    return 3;
  }

  /** Its size in a sections dashboard: half a section wide, or more. */
  getGridOptions(): Record<string, number> {
    return { columns: 6, min_columns: 6, rows: 3, min_rows: 3 };
  }
}

declare global {
  interface Window {
    customCards?: { type: string; name: string; description: string; preview?: boolean }[];
  }
}

if (!customElements.get(TAG)) {
  customElements.define(TAG, SailCastCard);
  window.customCards ??= [];
  window.customCards.push({
    type: TAG,
    name: "SailCast",
    description: "Today's rating and the next good window, for a sailor at a spot.",
    preview: true,
  });
}
