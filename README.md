# SailCast for Home Assistant

[![Marketplace: Default](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://www.hacs.xyz/docs/marketplace/)
[![GitHub release](https://img.shields.io/github/v/release/kedube/ha-sailcast)](https://github.com/kedube/ha-sailcast/releases)
[![CI](https://github.com/kedube/ha-sailcast/actions/workflows/ci.yml/badge.svg)](https://github.com/kedube/ha-sailcast/actions/workflows/ci.yml)
![Home Assistant 2026.11+](https://img.shields.io/badge/Home%20Assistant-2026.11%2B-41BDF5.svg)
[![License](https://img.shields.io/github/license/kedube/ha-sailcast)](LICENSE)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="custom_components/sailcast/brand/dark_logo.png">
    <img alt="SailCast" src="custom_components/sailcast/brand/logo.png" width="360">
  </picture>
</p>

SailCast is a Home Assistant integration for sailors. It turns wind, gust, wave, tide, current and weather forecasts into:

- a safety rating for every boat size, hour by hour
- a 0–100 sailing score for each sailor and boat
- the best sailing windows of the week
- plain-language advice

It adds a SailCast page to the sidebar, with a week calendar, a day view, an animated wind map and settings, plus entities and a calendar for automations.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/week-dark.webp">
  <img alt="SailCast's week view: the best time to sail this week with its score, the wind now and official warnings, and the week as a calendar with the sailing windows marked" src="docs/images/week-light.webp">
</picture>

> [!IMPORTANT]
> SailCast is advisory. Official forecasts and warnings come first, and the skipper always decides.

[What's in it](#whats-in-it) · [Install](#install) · [Set up](#set-up) · [Wind map](#the-wind-map) · [Dashboard card](#dashboard-card) · [Outside the US](#outside-the-us) · [Calendar](#your-own-calendar) · [Notifications](#notifications) · [AI briefing and Assist](#ai-briefing-and-assist) · [Entities and actions](#entities-and-actions) · [Troubleshooting](#troubleshooting) · [Limitations](#known-limitations) · [Development](#development)

## What's in it

- **Forecasts for the water:** wind, gusts and waves anywhere, with the wind from four weather models. Official warnings in the US, Canada and Europe, and the forecaster's written marine forecast in the US and Canada. Tides in the US, Canada, the Netherlands and Norway, and anywhere with a WorldTides key. Currents from NOAA's stations in the US, and a rough ocean model on open water anywhere.
- **Lightning:** with a lightning sensor such as Blitzortung's, a Tempest's or an Ecowitt station's, a strike within 10 miles makes every hour dangerous until 30 minutes after it.
- **Local corrections:** readings from buoys, airports and your own sensors nudge the next few hours, with a buoy's wind scaled from its anemometer to the 10 m forecasts use, and waves on rivers and lakes are worked out from the open water measured on the map. The day view shows the wind measured today beside the forecast, and how each model has done lately against those readings.
- **A sidebar panel:** the week as a calendar, each day hour by hour, an animated wind map with rain radar, and the settings. A dashboard card shows today and the next good window.
- **Your own calendar:** sailing windows go into it one at a time or automatically, and SailCast warns you when a planned sail's forecast gets worse.
- **Automations:** entities, a calendar, an action, and five blueprints for phone notifications.
- **AI, if you want it:** a briefing of your week from the AI provider you use in Home Assistant, and answers to sailing questions through Assist. The ratings always come from SailCast's own rules.
- **12 languages.**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/day-dark.webp">
  <img alt="SailCast's day view for a Saturday: the day's score and best window, advice for the day, the rating for each boat size, and the wind and gusts hour by hour" src="docs/images/day-light.webp">
</picture>

The [safety limits](docs/safety-limits.md) list every number the ratings use, and the [plan](docs/PLAN.md) explains the choices behind them.

## Status

Please [report problems](https://github.com/kedube/ha-sailcast/issues), above all a rating that doesn't match the conditions you saw.

## Install

SailCast needs Home Assistant 2026.11 or newer, and installs through the Marketplace.

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=kedube&repository=ha-sailcast&category=integration)

1. Select the button above to open SailCast in the Marketplace. Or go to **Settings → Marketplace** and search for **SailCast**.
2. Install SailCast. You can set it up right away, without a restart.

New versions show up under **Settings → Updates**, with their release notes. After an update, restart Home Assistant when **Settings → Repairs** asks you to.

## Set up

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=sailcast)

1. Select the button above, or go to **Settings → Devices & services → Add integration** and pick **SailCast**. It asks for nothing, and shows a safety note.
2. Open **SailCast** in the sidebar, and add your spots, boats and sailors on its **Settings** tab. SailCast's page under Devices & services edits the same settings.
   - **Spot:** a pin on the water, the kind of water, and which directions are offshore and open to waves. Place the pin on the map, find a place by name, or type its coordinates, such as 32.71, -117.23 or 32°42.6′N 117°13.8′W. SailCast then suggests the nearest tide station, current station, source of official warnings, buoy and airport; see [outside the US](#outside-the-us) for what each country has. You can add your own sensors too, such as a weather station on the dock.
   - **Boat:** a name, a size, a length, and whether it has navigation lights. With lights, hours after dark count too, so its windows can start before sunrise and run past sunset, and the week calendar shows the whole day instead of just daylight.
   - **Sailor:** their skill, their usual boat and others, and the days they sail, each with its own hours, such as 5 PM on weekdays and sunrise at weekends. A day can have a break in it, such as 9 AM to 11 AM and 3 PM to 7 PM. Optionally, what they enjoy (an ideal wind range, the coldest air they like, and how much rain they mind), and the Home Assistant user the panel opens on them for.

Only administrators can change settings. Everyone can pick their own spot, sailor and boat at the top of the panel, and SailCast remembers the choice on every device. For a day off, or a day you can't sail, change that one date's hours under the day in the week view; administrators can do it for any sailor, and others for the sailor linked to them.

Each sailor rates their own skill, which sets their limit for sustained wind: up to 10 kt for Beginner, 16 kt for Intermediate, and no limit for Advanced. Gusts don't count toward it.

[docs/settings.md](docs/settings.md) describes every setting and option, with its default.

## The wind map

The **Wind map** tab shows the wind or the gusts as colors, with particles that follow the wind. It opens on the spot's wind map area, and when you pan or zoom, the wind follows. Play through the week, jump to a day, or point at the map to read the wind there.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/map-dark.webp">
  <img alt="SailCast's wind map: the wind over the water around the spots as colors and moving particles, with seamarks, a time slider and days to jump to" src="docs/images/map-light.webp">
</picture>

**Rain radar** puts the newest radar picture over the wind, whatever time the slider shows, and looks for a newer one every five minutes. In and near the lower 48 states it's the National Weather Service's NEXRAD mosaic, through the Iowa Environmental Mesonet. Elsewhere it's RainViewer's free radar, which only has tiles to a regional zoom, so close up it's blurry. Your browser fetches the radar itself, from those services.

The wind comes as a grid of at most 15 × 15 points: about 2 km apart up close, and further apart as you zoom out. A grid is fetched only for what the map shows, kept for three hours, and used again whenever it covers the view, and nearby spots share one. Each point counts toward Open-Meteo's free allowance of 600 calls a minute, 5,000 an hour and 10,000 a day. So SailCast waits a moment when grids come too quickly, stops fetching them well before the daily limit, and shows the wind it already has instead.

## Readings and waves

Where a spot has a current, its wind and gusts are what a boat feels on the moving water: a current against the wind adds to it, and one with the wind takes from it, so 12 kt over a 1.5 kt ebb flowing the other way is 13.5 kt on board. Ratings, scores, windows, advice and the spot's wind and gust sensors all use that wind. The day view's wind chart says so, and its readout under the pointer gives the forecast over the ground too. Each sailing window says what the current does in it: its flow at its strongest, any slack water, and wind against it. That's in the week view, the window's tooltip, the calendar event, the dashboard card, and on the day view's tide chart, which shades the best window.

When a buoy, an airport or your own sensor has a fresh reading, SailCast compares it with the forecast for the same place and moves the spot's next few hours by the difference, fading out over six hours. The week view shows what's read now, with who read it and how long ago. Today's wind chart shows the past 12 hours as measured, as dots beside the forecast, and a line under the chart says where the wind is going over the next six hours, such as "Building 4 kt over the next 6 hours, direction holding SW."

Once a day, SailCast also checks how each weather model's forecast a day ahead did against the spot's wind readings over the past two weeks: your sensors' history in Home Assistant's recorder, else the buoy's, else the airport's. The day view's **Where these numbers come from** shows each model's average error and whether it reads high or low, and the same for SailCast's middle value. It's there to show how far to trust the forecast at each spot. It doesn't change the forecast or any rating. A visibility measured nearby can make the hour under way dangerous; a forecast one never does. An airport's visibility, often read inland, can only lower the forecast's, so it never clears fog forecast on the water.

When you add a spot, SailCast measures how far open water reaches each way from the pin, on OpenStreetMap's map. Rivers and lakes get waves worked out from the wind and that open water upwind. On open water, ocean model waves from a direction the spot is sheltered from are reduced. While a spot's waves aren't known, such as on a river before its open water is measured or while the wave forecast can't be had, its hours are rated caution at best. If the pin is on land, a buoy, airport, sensor or tide station stops reporting, or WorldTides' key is missing or refused, SailCast says so under **Settings → Repairs**.

## Dashboard card

SailCast adds a card for your dashboards with today's score and rating for a sailor's boat at a spot, and the next good window. Selecting it opens the panel. Add it under **Edit dashboard → Add card → SailCast**, and pick the spot, sailor and boat, or leave them empty to follow what each person last chose in the panel. In YAML it's `type: custom:sailcast-card`, with optional `spot`, `sailor` and `boat` IDs, which the card's editor fills in. The card follows your theme and language, and updates when SailCast does.

## Outside the US

The forecast, waves and airport reports work anywhere. Tides and official warnings come from each country's own services:

| Where | Tides | Official warnings |
| --- | --- | --- |
| US | NOAA's stations | The National Weather Service's marine zones, or its alerts for the pin on a lake, such as a Lake Wind Advisory |
| Canada | The Canadian Hydrographic Service's stations | Environment and Climate Change Canada's marine areas, whole or in part, such as Western Lake Ontario |
| Netherlands | Rijkswaterstaat's stations, above NAP | MeteoAlarm, from KNMI, including its warnings for the coastal waters and the IJsselmeer |
| Norway | Kartverket, worked out for the pin | MeteoAlarm, from MET Norway |
| Rest of Europe | With a WorldTides key | MeteoAlarm, from each country's weather service |
| Anywhere else | With a WorldTides key | None yet |

- **WorldTides** has tides almost anywhere, from a tide gauge near the pin or its global model. It needs your own key from [worldtides.info](https://www.worldtides.info): add it under **Settings → Devices & services → SailCast → Configure**. New accounts get 100 credits for a month, then a key costs $3.99 a year for 1,000 credits. A spot uses about 3 credits every five days.
- **The ocean model's tide** is there for any spot with nothing better, as a rough curve without highs and lows. Near the coast its times can be an hour or more off, so it's never picked for you, and SailCast doesn't use it for times or advice.
- **The ocean model's currents** are there for a spot on the open coast or in a bay with no current station near, as a rough guide. The model can't see how the coast squeezes the flow: against NOAA's predictions in late 2026, it read a third to half of the peak current in The Race and at the Golden Gate, and a tenth at San Diego Bay's entrance, though its turns came at about the right times. So it's never picked for you, it has no flood, ebb or slack, and the panel marks it as rough.
- **MeteoAlarm** warnings follow the regions within a few kilometers of the pin, so a lake shared by regions gets each one's warnings. Their outlines come from the file MeteoAlarm publishes for those who pass its warnings on. It isn't openly licensed, so SailCast doesn't include it: Home Assistant downloads it (about 33 MB) the first time a spot in Europe needs it, keeps a 1 MB copy, and looks for a newer one each month.
- **Canada's marine warnings** don't say when they end, so SailCast counts one from when it's issued to the end of the next day, or until it's lifted. US warnings issued until further notice are counted the same way.
- **The UK's strong wind and gale warnings** for coastal waters have no open feed, so UK spots get the Met Office's warnings for land and coast through MeteoAlarm, and SailCast's own wind limits.

Times show in Home Assistant's time zone, so a spot in another time zone shows its hours in yours.

## Your own calendar

To keep the time free, put sailing windows into a calendar of your own: any Home Assistant calendar that accepts new events, such as Local Calendar, Google Calendar or CalDAV.

- **One at a time.** Select a window in the week or day view, then **Add to calendar**. SailCast adds the event as you, so the calendar's own permissions apply. Select the window again to take it out.
- **Automatically.** Turn on automatic adding for a sailor, in Settings or from the week view. SailCast then adds that sailor's best window each chosen day, at most one a day, and keeps it in step with the forecast: it moves the event when the window shifts by 30 minutes or more or the sailor's default boat changes, and takes it out if the window goes away or the day is no longer chosen. A day without a forecast yet is left as it is. From 6 PM the evening before, it leaves the event alone. A day you take an automatic event out of isn't added again until you or an administrator puts it back, under the automatic adding's details.

SailCast watches every window it added. If one's forecast gets worse, it posts a notification and fires a `sailcast_planned_sail_changed` event, which an automation can turn into a phone notification. Calendars that can't change events, such as CalDAV, keep what was added; SailCast only warns.

Events and notifications are written in Home Assistant's language. An event you add from the panel is written in yours.

## Notifications

Five blueprints send SailCast's news to your phone through the Home Assistant app. Import one, then create an automation from it under **Settings → Automations & scenes → Blueprints**.

| Blueprint | What it sends | Import |
| --- | --- | --- |
| Tomorrow's sailing windows | The evening before, at a time you pick, each of a sailor's windows for the next day, with its times, score and wind. | [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fkedube%2Fha-sailcast%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsailcast%2Fwindows_tomorrow.yaml) |
| A planned sail got worse | SailCast's message when a window in your calendar no longer looks good, for every sailor or one. | [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fkedube%2Fha-sailcast%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsailcast%2Fplanned_sail_changed.yaml) |
| Great sailing window | When SailCast finds a window reaching a score you pick (80 unless you change it): a new one, or one whose score has risen to it, for every sailor, spot and boat or the ones you pick. Each window is sent once. | [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fkedube%2Fha-sailcast%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsailcast%2Fgreat_window.yaml) |
| New marine warning | When an official marine warning is issued for a spot, such as a small craft advisory, including one that starts later, with when it applies. | [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fkedube%2Fha-sailcast%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsailcast%2Fmarine_warning.yaml) |
| Strong gusts tomorrow | The evening before a day when the gusts at a spot reach a speed you pick (25 kt unless you change it) in daylight: the strongest, when it comes, and the hours at or over that speed. | [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fkedube%2Fha-sailcast%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsailcast%2Fgusts_tomorrow.yaml) |

The messages are SailCast's own, in Home Assistant's language; the titles are yours to change. For automations of your own, the `sailcast_planned_sail_changed` event has `sailor`, `spot`, `boat`, `start`, `end`, `calendar`, `title`, `rating`, `score`, `automatic` and `message`, and the `sailcast_window_found` event has `sailor`, `spot`, `boat`, `start`, `end`, `score`, `previous_score` and `message`. Each event in a sailor's SailCast calendar starts with a line for its window, such as "1 PM to 4:53 PM, score 80 (great). NW 5 to 6 kt, gusts to 15 kt."

## AI briefing and Assist

SailCast can use the AI provider you've set up in Home Assistant, such as OpenAI, Google Gemini, Anthropic or Ollama, in two ways. Both are optional, and SailCast stores no AI keys. The safety ratings and sailing windows always come from SailCast's own rules: AI explains and compares them, and never sets or softens one.

### The briefing

Turn it on under **Settings → Devices & services → SailCast → Configure**, where you can also pick which AI task writes it. Leave that empty to use Home Assistant's default, set under **Settings → System → AI**.

The week view then opens with a briefing for the sailor you picked: a headline, a few sentences that compare the days, spots and boats, up to three picks, and when to check again. It says how the wind and waves change, names official warnings first, and says where the weather models disagree. Each pick is one of SailCast's own windows, shown with SailCast's times and score, and selecting it opens that day. The day view shows the briefing's note for the day.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/briefing-dark.webp">
  <img alt="An AI briefing: a headline naming the week's best choice, a summary that compares the spots and names an official warning, two picked windows with SailCast's times and scores, and when to check again" src="docs/images/briefing-light.webp">
</picture>

SailCast writes a briefing when you open the panel or pick another sailor, if the forecast has changed since the last one. It keeps it, through restarts, until the ratings, windows or warnings it describes change. An open panel never asks the AI by itself: it says when the forecast has changed, and **Update the briefing** writes a new one.

Each briefing sends your AI provider the coming week at every spot in each of the sailor's boats, in your units, with the names of the sailor, boats and spots and the spots' notes, and nothing else. For three spots and two boats that's about 5,000 tokens, so with a paid provider each briefing costs a little.

### Notes for the AI

Each spot has **Notes for the AI**, in the panel's spot dialog and the spot's settings: up to 500 characters of local knowledge, such as when the sea breeze fills in or where it gets rough. The briefing and Assist use them to explain the conditions. They never change a rating.

### Ask Assist

SailCast also gives Assist tools to read its forecast, so you can ask "When's the best time to sail this weekend?" or "Is Saturday afternoon good for the keelboat at the harbor?". To turn them on, open your AI provider under **Settings → Devices & services**, change the settings of its conversation agent, and under **AI tools** select **SailCast**.

Answers are for the person asking: the sailor linked to their Home Assistant user, or, for someone with no sailor linked, the one they picked in the panel. Ask about another sailor by name. The tools only read the forecast; they can't change settings or calendars. A question sends your AI provider what it needs to answer: the forecast for that sailor, the names of the sailors and spots, and the skill and boats of the sailor asking. The briefing and Assist's answers about a day also get the forecaster's written marine forecast for it, where there is one, which the AI may explain with but never uses to change a rating.

The same tools work from outside Home Assistant, such as from Claude Desktop, through Home Assistant's [Model Context Protocol Server](https://www.home-assistant.io/integrations/mcp_server/) integration. It serves every integration's AI tools unless you pick some under its **Configure**, and since SailCast's tools only read, they're served with its read-only option on too. Answers are for the Home Assistant user the client signs in as.

## Languages

SailCast is in English, German, French, Dutch, Spanish, Simplified Chinese, Italian, Polish, Swedish, Russian, Czech and Brazilian Portuguese. SailCast's dialogs and its panel are in each person's own language, and calendar events and notifications in Home Assistant's.

The 11 translations were written by AI and haven't been checked by native speakers yet. If you sail and speak one of them, corrections are welcome, above all for the safety wording. [docs/translations.md](docs/translations.md) says where the strings are and has a glossary of the terms each language uses.

## Entities and actions

Each spot and each sailor is a device. Ratings and scores use the sailor's skill and usual boat.

| Entity | For | Example |
| --- | --- | --- |
| Safety rating now: good, caution, not recommended or dangerous, with the reasons | each sailor at each spot | `sensor.alex_harbor_rating` |
| Sailing score now, 0–100, in daylight, or at any hour if the usual boat has navigation lights | each sailor at each spot | `sensor.alex_harbor_score` |
| Good to sail now, during a sailing window | each sailor at each spot | `binary_sensor.alex_harbor_good_to_sail` |
| Next sailing window, at any spot | each sailor | `sensor.alex_next_sailing_window` |
| Sailing windows in each of their boats, read-only | each sailor | `calendar.alex_sailing` |
| Official marine warning in effect | each spot with a warning zone | `binary_sensor.harbor_marine_warning` |
| Wind, gusts, waves, water temperature and the next tides | each spot, off by default | `sensor.harbor_wind` |

`sailcast.get_forecast` returns a sailor's week at a spot: each day's windows, score and model agreement, and each hour's conditions, with every boat size rated at their skill.

```yaml
action: sailcast.get_forecast
data:
  spot: Harbor
  sailor: Alex
response_variable: forecast
```

Add `boat` to rate one of the sailor's other boats. An unknown spot, sailor or boat gives an error that names it.

## How often it updates

| What | How often |
| --- | --- |
| Forecast from four weather models | Every hour, or every 3 hours once Open-Meteo's free calls for the day run low |
| Model agreement | Every 6 hours |
| Waves | Every 3 hours |
| Official warnings | Every 5 minutes |
| The written marine forecast | Every hour; one more than a day old isn't shown |
| How the models did | Once a day, for each spot with wind readings |
| Tide and current predictions | Once a day for each station; WorldTides about every five days |
| Buoy readings | Every 20 minutes |
| Airport reports | Every 30 minutes |
| Your own sensors | Whenever the ratings are worked out, and live in the panel |
| Your lightning sensor | At each strike within 10 miles, and 30 minutes after it |
| The wind map's grids | When you open or move the map, kept for 3 hours |
| Rain radar | Every 5 minutes while it's on and the map is in sight |

Ratings, scores and windows are worked out again whenever new data comes in, and at the start of every hour.

## Troubleshooting

- **Settings → Repairs** lists what SailCast found wrong, and how to fix it: a pin on land, a buoy, airport, sensor or station that stopped reporting, Open-Meteo's wave forecast failing for half a day, Open-Meteo's free calls running low, and a missing or refused WorldTides key. The times these count from survive restarts, and turning SailCast off clears them.
- **Diagnostics** show each source's status and last error, the Open-Meteo calls used today, and each spot's last lightning strike, when and how far away. Download them from SailCast's menu under **Settings → Devices & services → SailCast**. They leave out where your spots are, every name, station and warning zone, your sensors and calendars, and your API key, so you can attach them to an issue.
- **Debug logging** records what SailCast fetches and when. Turn it on from the same menu, try again, then turn it off to download the log.

[Open an issue](https://github.com/kedube/ha-sailcast/issues) with the diagnostics and what you expected to see.

## Known limitations

- SailCast is advisory. Its tides, currents and warnings aren't for navigation.
- Times show in Home Assistant's time zone, also for a spot in another one.
- Outside the US, Canada and Europe there are no official warnings yet, and the UK's coastal strong wind and gale warnings have no open feed.
- The 11 translations haven't been checked by native speakers.
- Open-Meteo's free tier is for non-commercial use, and its daily limit is shared with everything else on your IP address.

## Remove SailCast

1. Go to **Settings → Devices & services → SailCast**, open its menu, and select **Delete**. That removes its entities, calendars and panel, and what it saved: panel preferences, planned sails, measured shorelines, tide predictions, warning regions, AI briefings, and the warnings, call count and source times it keeps through restarts.
2. To remove its program files too, uninstall SailCast in **Settings → Marketplace**, then restart Home Assistant.

Events SailCast added to your own calendars stay there, and automations made from its blueprints stop working. Delete them yourself if you don't want them.

## Development

You need [uv](https://docs.astral.sh/uv/) and Node 24 or newer.

| Command | What it does |
| --- | --- |
| `scripts/setup` | Creates `.venv` with Python 3.14, Home Assistant and the test tools, installs and builds the panel, and turns on the git hooks. |
| `scripts/develop` | Starts Home Assistant from `config/` with this integration, at <http://localhost:8123>. |
| `scripts/lint` | Formats and lints the Python and TypeScript. |
| `.venv/bin/pytest` | Runs the integration's tests. |
| `npm run dev` in `frontend/` | Rebuilds the panel on save. |
| `.venv/bin/python scripts/demo_data.py` | Writes the demo's data: the integration's own replies for the recorded San Diego week. |
| `npm run demo` in `frontend/` | Serves the panel with that data. Add `?mode=night`, `?units=metric`, `?view=day`, `?admin=0`, `?empty`, `?lang=de` or `?ai`, and `?ai=slow`, `?ai=stale` or `?ai=fail` for the briefing while it's written, out of date or failed. |
| `npm test` in `frontend/` | Runs the panel's tests. |
| `.venv/bin/python scripts/screenshots.py` | Takes this README's screenshots of the demo, in light and dark, into [docs/images](docs/images). The demo and a headless Chrome have to be running; the script's notes say how. |
| `.venv/bin/python scripts/record_fixtures.py` | Records the provider responses the tests run on. |
| `.venv/bin/python scripts/safety_limits_doc.py` | Writes [docs/safety-limits.md](docs/safety-limits.md) from the limits table. A test fails if it's out of date. |

On macOS, the python.org build of Python ships without SSL certificates. If you use it, run its "Install Certificates" command once, or Home Assistant can't reach any API.

### Releasing

Releases are made by hand: on GitHub, open **Actions → Release → Run workflow**, choose **minor** or **major**, tick **Beta** for a pre-release, and run it on `main`. Once CI passes, the workflow works out the version from the releases so far. Stable versions have two digits after the point, and a beta is named after the version it leads to:

| Last release | minor | major | minor, Beta | major, Beta |
| --- | --- | --- | --- | --- |
| 1.03 | 1.04 | 2.00 | 1.4.0b1 | 2.0.0b1 |
| 1.4.0b1 | 1.04 | 2.00 | 1.4.0b2 | 2.0.0b1 |
| 1.99 | 2.00 | 2.00 | 2.0.0b1 | 2.0.0b1 |

Home Assistant won't load a version like 1.04b1, but it loads 1.4.0b1 and orders it between 1.03 and 1.04, as the Marketplace does. Running the workflow again without **Beta** releases the version itself and ends its betas, and a minor release can still go out while the next major version's betas run. Betas are pre-releases, offered only where SailCast's **Pre-release** switch is on in the Marketplace.

The workflow saves the version in `manifest.json` and commits it to `main`, unless `main` already has it. Then it builds the panel and publishes a GitHub release tagged with the bare version, such as `1.04` or `1.4.0b1`, with `sailcast.zip` for the Marketplace to install. A stable release's notes list the commits since the stable release before it, so they include what its betas brought; a beta's list the commits since the release before it. Notes written in `.github/release-notes/<version>.md`, such as `1.00.md`, are used instead. To see the next version first, run `.venv/bin/python scripts/bump_version.py minor` or `major`, with `--beta` for a beta.

### Privacy

The repository holds no personal data. Tests run on responses recorded at made-up spots in San Diego, and in the Solent, the Wadden Sea and on Lake Garda for sources abroad. Canada's tide predictions and MeteoAlarm's region outlines can't be passed on, and WorldTides needs a key, so their tests use made-up data. The git hooks that `scripts/setup` turns on check every commit and commit message against a list of private terms kept outside the repository, in `~/.config/sailcast/private-terms.txt` or the file named by `SAILCAST_PRIVATE_TERMS`. Put one term per line, matched as a whole word. Lines starting with `re:` are regular expressions.

## Credits

- Weather and marine data: [Open-Meteo](https://open-meteo.com), under CC BY 4.0. SailCast stays within its free tier for non-commercial use.
- Tide and current predictions: [NOAA CO-OPS](https://tidesandcurrents.noaa.gov). Marine warnings and written forecasts: the [National Weather Service](https://www.weather.gov). Neither is for navigation.
- Canadian tides: the [Canadian Hydrographic Service](https://www.tides.gc.ca), under its [licence](https://www.tides.gc.ca/en/licence-agreement); the panel shows its notice with them. Canadian marine warnings and forecasts: Data Source: [Environment and Climate Change Canada](https://eccc-msc.github.io/open-data/licence/readme_en/).
- Dutch tides: [Rijkswaterstaat](https://rijkswaterstaatdata.nl/waterdata/) (CC0). Norwegian tides: ©[Kartverket](https://www.kartverket.no/en/api-and-data/terms-of-use) (CC BY 4.0). Tides with your own key: [WorldTides](https://www.worldtides.info/copyright). The ocean model's sea level: Open-Meteo, with E.U. Copernicus Marine Service information.
- European warnings: [MeteoAlarm](https://meteoalarm.org) (EUMETNET), from each country's national weather service, under terms equivalent to CC BY 4.0. None of these is for navigation.
- Buoy readings: NOAA's [National Data Buoy Center](https://www.ndbc.noaa.gov). Airport reports: the [Aviation Weather Center](https://aviationweather.gov). The models' past forecasts: Open-Meteo's Previous Runs API.
- Rain radar: the National Weather Service's NEXRAD mosaic through the [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu) (public domain), and weather data by [RainViewer](https://www.rainviewer.com), whose free API is for personal use.
- Place search: [Photon](https://photon.komoot.io), on OpenStreetMap's data (© OpenStreetMap contributors, ODbL).
- Maps: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, through Home Assistant's own map tiles, with [OpenFreeMap](https://openfreemap.org) as a fallback; seamarks from [OpenSeaMap](https://www.openseamap.org) (CC BY-SA 2.0). Drawn with [MapLibre GL JS](https://maplibre.org) (BSD-3-Clause). The shoreline that fetch is measured on is OpenStreetMap's water, from [OpenFreeMap](https://openfreemap.org)'s tiles (© OpenMapTiles).
- The panel bundles [Lit](https://lit.dev) (BSD-3-Clause), MapLibre GL JS and [Material Design Icons](https://pictogrammers.com/library/mdi/) (Apache-2.0 icons, MIT code). Their license notices ship with it, in `custom_components/sailcast/frontend/THIRD_PARTY_LICENSES.md`.
- Wordmark: [Outfit](https://github.com/Outfitio/Outfit-Fonts), under the SIL Open Font License 1.1. More in [docs/brand](docs/brand/README.md).

## License

[GPL-3.0](LICENSE)
