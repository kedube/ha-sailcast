import { describe, expect, it } from "vitest";

import { choose } from "./card";
import type { SailCastConfig } from "./types";

const settings = {
  spots: [{ id: "spot_harbor" }, { id: "spot_bay" }],
  sailors: [
    { id: "sailor_alex", boats: ["boat_keelboat"] },
    { id: "sailor_sam", boats: ["boat_dinghy", "boat_keelboat"] },
  ],
} as unknown as SailCastConfig;

describe("choose", () => {
  it("takes the card's choice, else the panel's, else the first", () => {
    expect(choose({ type: "custom:sailcast-card" }, settings, {})).toEqual({
      spot: "spot_harbor",
      sailor: "sailor_alex",
      boat: "boat_keelboat",
    });
    expect(
      choose({ type: "custom:sailcast-card" }, settings, {
        spot: "spot_bay",
        sailor: "sailor_sam",
        boat: "boat_keelboat",
      }),
    ).toEqual({ spot: "spot_bay", sailor: "sailor_sam", boat: "boat_keelboat" });
    expect(
      choose(
        { type: "custom:sailcast-card", sailor: "sailor_sam", boat: "boat_dinghy" },
        settings,
        {
          spot: "spot_bay",
          sailor: "sailor_alex",
        },
      ),
    ).toEqual({ spot: "spot_bay", sailor: "sailor_sam", boat: "boat_dinghy" });
  });

  it("passes over what's gone, and a boat the sailor doesn't sail", () => {
    expect(
      choose(
        { type: "custom:sailcast-card", spot: "spot_gone", boat: "boat_dinghy" },
        settings,
        {},
      ),
    ).toEqual({ spot: "spot_harbor", sailor: "sailor_alex", boat: "boat_keelboat" });
    expect(choose({ type: "custom:sailcast-card" }, { ...settings, spots: [] }, {})).toMatchObject({
      spot: undefined,
    });
  });
});
