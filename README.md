# flight-deal-finder

> [!IMPORTANT]
> **This project does not search OTAs or flight comparison sites (Booking.com, Agoda, Expedia, Trip.com, Skyscanner, KAYAK, HotelsCombined, Google Flights, Naver Flights, etc.).**
> Most of their terms of use prohibit access by automated means or AI assistants regardless of commercial purpose, or block search paths in robots.txt, so we do not use them as a matter of policy. Prices are checked only on **airline official websites** whose terms allow it. See the "Search eligibility" tables below for the per-site assessment.

A **personal** tool that finds, records and compares the lowest airfares and airline sales using airline official websites and free web search. It is run on demand through the Claude Code `/flight-search` skill. Each run asks for the origin, destination and dates and **searches fresh every time**.

## Principles

1. **Non-commercial, personal use only.** Collected price information is never sold, redistributed, monetized through ads or affiliate programs, or provided to other services. It is for planning the user's own trips.
2. **Free tools only.** No paid APIs, paid plans or services that may incur charges. Currently used: Claude's web search and in-app browser, the Python standard library, and a free exchange-rate API (Frankfurter).
3. **Respect terms of use and copyright.**
   - Sites whose terms prohibit automated access or scraping are not searched with the browser.
   - Sites whose terms are open to interpretation (ambiguous) or could not be checked are not used either.
   - If robots.txt blocks the search paths, the site is not used even when its terms have no prohibition (classified as ambiguous).
   - Page text, images and wording are not stored; only facts are recorded (price, date, flight number, source URL, time checked).
4. **Never bypass blocking.** Bot-check screens, CAPTCHAs and login prompts are not passed; they are recorded as "search failed". No account creation, booking or payment.
5. **Use only at the level of a person searching by hand.** Each run is limited to a few date searches per airline, with no repeated or bulk queries.
6. **When in doubt, don't use it.** New sites, APIs and libraries are checked first for cost and terms; if the assessment is unclear, they are not adopted.

> The terms assessments in this document are an individual's reading of the terms and are not legal advice. Prices in reports are values at the time checked; re-check on the airline's official website before booking.

## Search eligibility (terms checked: airlines 2026-11-29, comparison and travel agency sites 2026-11-30)

The airline list is a reference record, not a fixed roster. Each search re-checks which airlines actually operate the route: new airlines are added after their terms are checked, and airlines that no longer operate the route are removed from it (the same applies to any route, such as Vietnam, Hawaii or Europe). The source of truth for the assessment is `browser_access`, `terms_url`, `terms_checked` and `terms_note` in [`config/airlines.toml`](config/airlines.toml). The tables below are a human-readable copy; when an assessment changes, both are updated together.

### ✅ Date search with the browser allowed (no clause prohibiting automated access)

| Airline | Use | Summary of terms |
|---|---|---|
| ZIPAIR | Nonstop | Prohibits only commercial use, interfering with other users' access, and similar |
| JAL | Nonstop | Same format as ZIPAIR. Prohibits commercial use |
| ANA | Nonstop | Prohibits commercial use and interfering with service operation; copying limited to personal use (checked 2026-11-29) |
| Malaysia Airlines | Nonstop (Tokyo–Kuala Lumpur) | Content is for personal non-commercial use; copying allowed for personal non-commercial purposes; no clause on automated access in the terms. robots.txt blocks only login and a few internal paths (checked 2026-11-30) |
| Thai VietJet | Nonstop | No separate website terms page found and no relevant wording in the fare conditions. robots.txt allows everything |
| Korean Air | Via Korea | Restricts only interfering with others' use and similar |
| Jeju Air | Via Korea | Prohibits only copying or distributing information obtained from the site for commercial purposes |
| Eastar Jet | Via Korea | Prohibits only commercial copying or distribution and business interference. robots.txt allows everything |
| Peach | Via Korea (Narita–Seoul) | Allows only viewing information for personal purposes and prohibits copying for any other purpose |

### ⚠️ Ambiguous → not used

| Site | Reason |
|---|---|
| Thai Airways | Prohibits storing or using site materials without approval. robots.txt blocks booking paths |
| Asiana Airlines | Prohibits copying or reproducing information obtained during use without prior consent |
| Trip.com | Terms have no prohibition on automated access and allow copying for personal use (version of 2026-08-25), but robots.txt blocks flight search result paths |
| Kiwi.com | No clause prohibiting bots, but states that price information is owned by Kiwi; robots.txt blocks `/search` and `/flights` for generic bots |
| skyticket | No clause prohibiting automation, but a catch-all ban on "acts the company deems inappropriate"; robots.txt blocks search result paths |
| Airtrip (エアトリ) | Prohibits only copying beyond personal use; the original text was checked only through a summary |
| Travelpayouts (Aviasales) Data API | Appears free, but its intended purpose is affiliate promotion, so personal research falls outside it. Decided not to adopt |

### ❌ Explicitly prohibited → not used

| Site | Summary of terms |
|---|---|
| Thai AirAsia X (AirAsia) | Prohibits crawlers, robots, data extraction tools and automated scraping |
| Trinity Air (formerly T'way Air) | Lists abnormal access such as macro programs as grounds for restricting use |
| Google Flights | Prohibits automated access that violates robots.txt, and robots.txt blocks flight search paths |
| Skyscanner | Prohibits collecting data with unauthorized automated programs or bots |
| KAYAK | Prohibits scraping and automation tools without written permission |
| HotelsCombined | Prohibits access by automated means such as robots and scrapers |
| Booking.com | Prohibits, without written permission and regardless of commercial purpose, access or copying by robots, automated means and **AI assistants that operate the browser** (A15.2, version of 2025-09-15; unchanged in the version effective 2026-12-10) |
| Agoda | Prohibits automated means including AI assistants, with the same wording as Booking.com (1.3.5, version of 2026-10-21) |
| MyRealTrip | Notice prohibiting unauthorized copying and scraping of content; robots.txt on the flight domain blocks everything |
| Naver Flights | robots.txt explicitly prohibits bot access for AI training and RAG and blocks search results (terms text not checked) |

### ❓ Could not be checked → not used

| Site | Reason |
|---|---|
| Jin Air · Air Busan · Air Seoul | Cloudflare bot blocking (403) on access prevented reading the terms |
| Expedia | The terms page does not open (CAPTCHA, 429). Search summaries indicate a clause prohibiting automated means, and robots.txt also blocks flight search result paths |

## Terms re-check rules

Terms can change without notice, so assessments are not fixed and are checked again.

- **Automatic reminder**: `python -m fdf prepare` marks `terms_recheck: true` for airlines with `browser_access = "allowed"` whose terms check date (`terms_checked`) is more than **180 days** old. The skill re-reads the terms before searching that airline and does not search it if a prohibition has appeared.
- **Manual re-check (occasionally, at least every 180 days)**: Sites not in use (ambiguous, prohibited, could not be checked) are also re-checked to see whether the assessment has changed. "Could not be checked" sites in particular may become readable once blocking is lifted.
- **When changing an assessment**:
  1. Record the terms URL and the date checked in `config/airlines.toml`.
  2. Update the tables in this README at the same time.
  3. A site changed from allowed to prohibited or ambiguous is removed from searches immediately (changing `browser_access` is enough).
  4. A change from ambiguous, prohibited or could-not-be-checked to allowed is made only after confirming in the original terms that there is no clause prohibiting automated access.
- **When adding a new site or API**: Check principles 2, 3 and 6 above first, and use it only after recording the assessment and its basis.

## Usage

1. If needed, change the default conditions that are not asked each time in `[defaults]` of `config/routes.toml` (number of stops `max_stops`, allowed connection airports `allowed_via`, baggage allowance, departure/arrival time windows `*_window`, etc.). Time windows default to any time.
2. Open Claude Code in this folder and run `/flight-search`. It asks in turn for the origin, destination, departure date, return date (or one-way) and the number of adult passengers (`--adults N` for `python -m fdf prepare`, default 1; children and infants are not supported yet). Extra conditions added to an answer, such as "nonstop only" or "no morning departures on the return", apply to that run only.
   - Each airline is searched with that number of adults, and every price is the total shown for all adults (baggage fees too). With 2 or more adults the report also shows the per-person amount (total ÷ adults). Fare-calendar prices are per person, so the report multiplies them by the number of adults before comparing them with totals.
   - Up to 6 representative departure dates are sampled from the date range; gaps are covered by the airlines' fare calendars.
   - Which airlines operate the route is re-checked by web search, but a check made for the same route within the last 30 days (`carrier_recheck_days` in `config/settings.toml`) is reused, since airlines rarely start or stop serving a route from one month to the next.
   - For round trips, each airline is searched both as a round trip and as one-way tickets (outbound on your departure date, return on your return date), so the outbound and return flights can be on different airlines. Per-direction amounts shown inside a round-trip search are never recorded as one-way fares, because they cannot be bought on their own.
   - Each airline's fare calendar is read first. If its lowest calendar price, which is the cheapest that airline can offer on that date, is already at or above the 5th-cheapest total in the recommended TOP 5 (for a one-way search on a round trip, the calendar price plus the cheapest confirmed one-way fare in the other direction; on a one-way route, the calendar price alone), the detailed search for that airline and date is skipped.
3. Results are saved per run in `search_log/<datetime>_<route key>/` (`params.json` conditions, `results.json` raw results, `fares.json` normalized fares, `report.html` and `report.md` reports, `summary.json` summary). Open `report.html` in a browser for the easiest view. The report uses only prices found in that run. The top part covers only the exact dates you entered; the bottom part also includes nearby dates (± flexible days). In this order:
   - **① Recommended TOP 5 for the dates you entered**: round-trip fares and pairs of one-way tickets on any airlines merged and sorted by total including baggage, using confirmed prices only. Each entry shows nonstop (✅) or connection (🔁) per direction, flights and times (with connection waits), fare type, baggage allowance, change/refund rules, how far the price was confirmed, and booking links to the airlines' official sites. A pair of one-way tickets is marked "⚠ 항공권 2장" (two separate tickets: changes, refunds and baggage are handled separately).
   - **② Outbound one-way TOP 10** and **③ Return one-way TOP 10** for your departure and return dates only (number set by `direction_top_n` in `config/settings.toml`): one-way fares, including one-way calendar prices (≈, times unknown) where no detailed fare was found for that airline and date. One-way trips have no ③.
   - **④ Cheapest combinations TOP 5 including nearby dates**: confirmed totals (●) and fare-calendar estimates (≈) within ± flexible days, your dates included, mixed and sorted by total and compared with the TOP 1 for your dates. For the same dates and the same airlines, only the confirmed price is shown. If the list would contain only estimates, its last row is replaced by the cheapest confirmed price so that at least one bookable fare always appears. Estimates may exclude taxes or baggage. One-way fare calendars can be combined across airlines; per-direction amounts from a round-trip search are only combined within the same airline.
   - **⑤ One-way TOP 10 by date**: one table per outbound date, then per return date, within ± flexible days. In `report.html` each date is a collapsible block and only your dates are open at first.
   - If the same conditions (including the number of adults) were searched before, the lowest total is compared with that run.
   - Searches skipped because of the calendar price are listed in their own section, separate from failed searches.
   - A malformed record in `results.json` is rejected on its own with the reason shown in the report; the rest of the run still goes through.
4. Answering yes to the final question, which offers to show current sales as well, adds the sale status of all registered airlines. To see only sales without a fare search, run `/flight-search 특가` (the argument means "sales").
   - Ongoing sales (marked "ending soon" within 7 days of the end) and announced upcoming sales (marked "starting soon" within 30 days of the start)
   - Possible sales within 30 days: a **forecast** based on past sale history, not an actual announcement (with links to the evidence)
   - Results are saved in `sale_log/<datetime>/` (`results.json` raw results, `report.html` and `report.md` reports with the same content, `summary.json` summary). Open `report.html` in a browser for the easiest view.
5. Sale history, sale page URLs and exchange rates are accumulated in a local DB (`data/fdf.sqlite`, not committed to the repository) and used for "past sale periods by airline".

Tests: `python -m unittest discover -s tests`

For the detailed structure, see [`CLAUDE.md`](CLAUDE.md); for the search method, see [`docs/search-method.md`](docs/search-method.md); for the step-by-step browser search order per airline, see [`.claude/skills/flight-search/airline-recipes.md`](.claude/skills/flight-search/airline-recipes.md). These documents are written in Korean.
