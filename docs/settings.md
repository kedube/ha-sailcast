# SailCast settings

SailCast's settings are its spots, boats and sailors, plus a few options. Change them on the **Settings** tab of the SailCast panel, or under **Settings → Devices & services → SailCast**. Both edit the same settings, and only administrators can change them. Saving a change updates the panel, entities and calendars right away.

Adding SailCast itself asks for nothing. Its dialog shows a safety note, and SailCast is ready once you submit it.

## Spots

A spot is a place you sail from. Each one is a device, with its own entities.

| Setting | What it does |
| --- | --- |
| Name | The spot's name in the panel and in entity names, such as Harbor or Lake. |
| Location | A pin on the water where you sail. Place it on the map, find a place by name, or type its coordinates in decimal degrees or degrees, minutes and seconds. The circle around it, reaching 15 km from the pin unless you change it (2 to 50 km), sets the area the wind map opens on. |
| Water | Open coast, bay, estuary or river, or lake. Rivers and lakes get waves worked out from the wind and the open water upwind. Open coasts and bays get the ocean model's waves. |
| Offshore wind | The directions wind blows away from the shore from. In a dinghy, an offshore wind of 8 kt or more makes the rating one level worse, and 12 kt or more makes it at least not recommended. |
| Open to waves from | The directions with open water, where waves can build. The ocean model's waves from other directions are reduced. Left empty, SailCast uses the directions it measures on the shoreline. |
| Open water upwind | Rivers and lakes only. SailCast measures how far open water reaches each way from the pin; set this to use one distance instead. |
| Least depth | Optional: the shallowest depth on your way out, such as the channel or your mooring, as the chart gives it, below zero where it dries (-10 to 50 m). With a boat's draft and a tide station whose heights are above a chart datum, hours when the tide leaves less than the draft plus 1 ft (0.3 m) there are not recommended, and the day's advice says when. |
| Notes for the AI | Up to 500 characters of local knowledge, such as when the sea breeze fills in or where it gets rough. The AI briefing and Assist use them to explain the conditions; they never change a rating. |

### Data sources

After the spot, SailCast suggests the nearest sources for its pin. Pick **None** to leave one out. [Outside the US](../README.md#outside-the-us) says what each country has.

| Setting | What it does |
| --- | --- |
| Tide station | Tide heights, highs and lows. The ocean model's rough tide is only there to pick by hand when nothing else covers the spot. |
| Current station | For the rule on wind against the current, the advice on strong current, and the wind on the water. Pick one only if it's close to where you sail. On the open coast and in bays, the ocean model's currents can stand in where no station is near; they're rough and often read half or less of the real current near the coast, so they're never picked for you. |
| Official warnings | Where official warnings, such as a Small Craft Advisory, come from. On a lake with no marine zone, pick the National Weather Service's alerts at the pin. |
| Buoy | Readings of wind, waves and water temperature from a buoy or coastal station. A fresh reading nudges the next few hours. |
| Airport | Hourly reports of wind, visibility and air temperature. If there's a choice, pick one near the water. Its visibility can only lower the forecast's. |
| Your own sensors | Wind speed, gusts, wind direction, air temperature and water temperature from your own weather station or a boat's instruments, and a **lightning distance** sensor such as Blitzortung's, a Tempest's or an Ecowitt station's: a strike within 10 miles (16 km) makes every hour dangerous for every boat until 30 minutes after it. The lightning sensor measures from its own location, which for Blitzortung is Home Assistant's home unless you set it otherwise. They come first, ahead of the buoy and airport, and SailCast takes them to be at the spot. A reading can raise the forecast wind, gusts and waves any amount but lower them by at most a quarter, so a broken or sheltered sensor can't hide a strong wind. |

## Boats

| Setting | What it does |
| --- | --- |
| Name | The boat's name in the panel and the calendar. |
| Size | Dinghy or beach cat, small keelboat, cruiser or large cruiser. Each size has its own limits for wind, gusts and waves, listed in [the safety limits](safety-limits.md). |
| Length | Shown with the boat. The size sets its limits; the length also sets how fast the advice takes the boat to sail, for the warning about a strong current. |
| Draft | Optional: how deep the boat reaches below the water (0.1 to 10 m). With a spot's least depth, hours when the tide leaves too little water under it are not recommended. |
| Navigation lights | Turn it on if the boat has working navigation lights. Then hours after dark count too: they're rated and scored, and windows can start before sunrise and run past sunset, within the sailor's times. Off by default, so a boat without lights is only rated in daylight. |

## Sailors

A sailor is a person who sails. Each one is a device, with ratings, scores and windows for every spot.

| Setting | What it does |
| --- | --- |
| Name | The sailor's name in the panel, entity names and notifications. |
| Skill | Beginner, up to 10 kt of sustained wind; Intermediate, up to 16 kt; or Advanced, with no wind limit, only guidance. Each sailor rates their own skill. Gusts don't count toward the limit, and skill never loosens an official warning or a rating of dangerous. |
| Usual boat | The boat SailCast rates unless the sailor picks another. |
| Other boats | Other boats the sailor takes out. The panel can rate any of them. |
| Sailing days | The days windows are found on. Every day unless you change it. |
| Hours each day | When windows can start and end, set for each sailing day, such as 5 PM on weekdays and sunrise at weekends. A day can have up to four stretches, for a break in the day, such as 9 AM to 11 AM and 3 PM to 7 PM: in the panel, **+** adds one and **×** takes it out. Each stretch has its own windows, and stretches can't overlap, though one can start where another ends. A day without hours, or a start or finish left empty, follows sunrise and sunset, or allows any hour in a boat with navigation lights. Sailors saved before each day had its own hours keep their one start and finish on every sailing day. Where the clock is set off from UTC by half an hour, as in Adelaide, forecast hours start at half past, so an hour counts when most of it is inside a stretch. |
| Home Assistant user | The panel opens on this sailor for that user. |

### One day's hours

For one date, such as a day off, change the hours under that day in the week view: **Free all day**, **Not sailing**, or hours of its own, with a break in the day if you like. Only that date changes, and SailCast forgets the change once the day has passed. **Back to usual hours** undoes it. Administrators can change any sailor's day, and other users the sailor that's linked to them. These changes are kept by SailCast, not in the sailor's settings.

### Comfort

What the sailor enjoys. These change scores, never a safety rating.

| Setting | What it does |
| --- | --- |
| Ideal wind from, up to | Narrows each boat's ideal wind range. Left empty, the boat's own range is used, up to the skill limit. |
| Coldest air they enjoy | Scores drop in colder air. Left empty, 50 °F (10 °C). |
| Rain | Avoid rain, a little rain is fine, or rain doesn't bother them. A little rain is fine unless you change it. |

### Automatic calendar

Adds the sailor's best window each chosen day to a calendar, at most one event a day, and keeps it in step with the forecast until 6 PM the evening before. Events on days that are no longer chosen are taken out until then. Only an administrator can change these settings; the sailor's own user can open the details to put back days they took out. [Your own calendar](../README.md#your-own-calendar) explains how it works.

| Setting | What it does |
| --- | --- |
| Calendar | Any calendar that accepts new events, such as Local Calendar, Google Calendar or CalDAV. Leave empty to turn automatic adding off. |
| Days | The days to add a window on. Needed when a calendar is set. |
| Only windows scoring | Good or better, 60 and up, or great, 80 and up. Good or better unless you change it. |
| How far ahead | Today and tomorrow, the next 3 days, the next 5 days, or the whole week. The next 3 days unless you change it, since forecasts change most beyond three days. |
| Spots | The spots to add windows from. When windows at different spots overlap, only the best one is added. Needed when a calendar is set. |

## Options

Under **Settings → Devices & services → SailCast → Configure**. Saving reloads SailCast.

| Option | What it does |
| --- | --- |
| WorldTides API key | Tide predictions anywhere, from [worldtides.info](https://www.worldtides.info), with your own account. A spot that uses it costs about 3 credits every five days. The key stays in Home Assistant and never reaches the panel. Leave empty to remove it. |
| Write AI briefings | Adds the AI briefing to the panel: the best times to sail this week across the sailor's spots and boats, and a note for each day. Off unless you turn it on. See [AI briefing and Assist](../README.md#ai-briefing-and-assist). |
| AI task | The AI task that writes briefings. Leave empty to use Home Assistant's default, set under **Settings → System → AI**. |
