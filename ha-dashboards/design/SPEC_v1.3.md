# Battery Bank Compact

> **Original design (release 3.0.0).** Later decisions override it: [`PLAN.md`](PLAN.md) §6, §9 and §10 (nominal
> capacity source, 3.1 layout and cell colours, 3.2 single dashboard). Bluetooth (3.3) is not covered: it adds the
> charge status, more settings and a second write path. Current behaviour: [`CONTRACTS.md`](../CONTRACTS.md) and the
> [add-on manual](../../jkbms2mqtt/DOCS.md).

Functional and technical design for Home Assistant — version 1.3 — 1 December 2026

**Goal:** a concrete build specification for a coding agent. This document describes the dashboard to be built; it is not an implementation that is already installed or validated live. The design examples use six packs of 16 cells and 314 Ah. In the implementation, the number of packs, bus addresses, cell configuration and capacity are derived from the installation or configured explicitly.

**Core decision:** native Home Assistant views, one locally bundled frontend module for the battery presentation, standard Home Assistant cards for ordinary history and settings, and the existing jkbms2mqtt backend for discovery and durable measurements. The base version needs no additional HACS projects.

The words **must** and **must not** are acceptance requirements. A **proposal** is an explicitly chosen implementation direction that the coding agent may replace only with a substantiated reason. The illustrative values are not new BMS settings or electrical limits.

**Incorporated in version 1.1:** all dashboard texts in English; DC current in A and energy in kWh without duplicate DC power fields; BMS status names Charge/Discharge/Balance; color legend on every tab with red MIN and green MAX marking; mandatory bank aggregation at the top of Capacity and field legend at the bottom; all BMS settings directly visible without a collapsible menu.

**Incorporated in version 1.2:** explicit theme colors for all titles, section headings and text; settings and diagnostics in one vertical column at every screen width; below every readable setting name a more subtle recognition label from the JK BMS app/software, with a verified link to the same source setting.

**Incorporated in version 1.3:** Lifetime as the default for capacity development, period selection, cumulative usage data, annual development, permanent history and optional controlled import of existing HA history.

## 1 Goal and principles

The dashboard is opened occasionally to answer quickly:

1. Is the complete bank reachable, and does a BMS report a problem?
2. Which pack deviates in SoC, current, temperature or cell spread?
3. Which cell or setting explains a conspicuous pack?
4. How do usage and available capacity develop?

The primary information hierarchy is **bank → pack → cell and settings**. With six packs, the first page must give a compact overview on a normal desktop screen. A phone may scroll vertically; there, readability takes precedence over squeezing everything onto one screen.

Energy control, tariffs, charge scheduling, feed-in strategy, PV forecasts and whole-house optimization are outside this version. What is visible: the present DC current in A and the measured energy in kWh that has passed through the battery. Those are diagnostic usage data.

The dashboard does not invent a composite health score. It shows the underlying signals, the provenance of capacity and the quality of the data. A low state of charge is not in itself a defect. A highest or lowest cell value is not in itself an alarm.

### Language and units for all screens

All of the dashboard's own texts are **English**: titles, labels, statuses, chart axes, legends, messages, empty states and accessibility texts. This design documentation is also in English, with the exact UI labels where relevant. A visible pack name is user data and does not have to be translated.

Native Home Assistant components and system dialogs follow the HA profile language. For a fully English display of those parts as well, the dashboard is used and validated with the HA profile language English. Custom card titles and entity names are explicitly configured in English. The implementation does not change the profile language automatically and uses no private locale overrides. [11]

| Context | UI convention |
|---|---|
| DC current | `Current` in A; the bank header uses `Bank current` |
| DC energy | `Charged energy` and `Discharged energy` in kWh |
| DC power | No W/kW field, tile, tooltip or chart on any tab; current is the visible measure of present usage |
| AC, if added later | `AC current` in A and `AC power` in W, named separately |
| Voltage | V for bank/pack/cells; mV for cell spread |
| Capacity reference | Ah for the BMS/nameplate capacity and kWh for the energy capacity; Ah is not called energy |
| Other diagnostics | SoC/SoH in %, temperature in °C and cycles as a count |

A technically internal DC power signal may continue to exist for energy integration. The prohibition concerns the visible duplicate presentation of DC power; the kWh calculation keeps using V × I over time. This version does not add an AC page.

## 2 Tabs and navigation

Dashboard title: **Battery Bank Compact**. Proposed dashboard route: `/battery-bank-compact`.

| Order | Tab | Route | Content |
|---|---|---|---|
| 1 | Bank | `/battery-bank-compact/bank` | Bank status and compact stacked pack rows |
| 2 | Overview | `/battery-bank-compact/overview` | All packs as detailed cards in Battery Pack Card style |
| 3 | Capacity | `/battery-bank-compact/capacity` | Capacity, usage, history and measurement quality per pack |
| 4 through 3 + N | Name of the pack | `/battery-bank-compact/pack-<pack_id>` | Full details of exactly that pack |

`pack_id` is a stable, URL-safe internal identity. A visible name such as `Pack 01 · Master` is separate from this identity. The current bus address remains visible in the details. The current jkbms2mqtt uses the actual bus address; address 0 is therefore BMS_0, without implicit conversion to BMS_1. [1][2]

### Navigation requirements

- All pack rows and pack cards on Bank, Overview and Capacity open the same detail tab of that pack.
- Pack detail pages are ordinary visible HA views. Do not use `subview: true` for them.
- A direct URL, browser back and reload work. The selected tab remains recognizable.
- The name of a pack may change without changing route, history or identity.
- Use the native HA tab strip. With many packs every tab remains reachable, also on mobile.
- On the three overview pages the whole pack presentation is one primary navigation action. Nested click targets must not unintentionally intercept this action.
- On a detail page, measured values may open the normal Home Assistant More info view.
- The order of packs is stable. The default is the recorded installation order; an explicit user order may replace it. Do not keep re-sorting by SoC or alarms.
- With zero discovered packs, Bank, Overview and Capacity continue to exist with an understandable empty state.

HA supports views and native navigation actions. Custom elements need a small, tested navigation adapter; a real internal URL link is the fallback option. No home-made router. [7][8]

## 3 Bank

### Layout

From top to bottom:

1. A compact bank header with total SoC, DC current, nominal energy, availability and alarm status.
2. A quiet context line with the main spreads and the time of the latest data.
3. One stack of horizontal pack rows, in the design language of the stacked battery display.
4. An always visible legend at the bottom with color meaning, current direction and an explanation of bank SoC.

The compact pack rows use the same surfaces, battery shape, color accents and status labels as the detailed Battery Pack Card. The page does not get a permanently black cabinet when HA uses a light theme.

### Bank header

| Field | Meaning and presentation |
|---|---|
| State of charge | BMS SoC weighted by nominal energy; no unexplained word Weighted in the header |
| Bank current | Sum of current pack currents in A; sign and text Charging/Discharging/Idle |
| Packs reporting | For example `6 / 6 current`; numerator and expected set visible |
| BMS alarms | `No BMS alarms` or number of reporting packs; never reassuring green when alarm data is missing |
| Nominal bank capacity | Sum of the recorded nominal pack energy in kWh, explicitly a nominal reference |

The legend explains State of charge: `Pack SoC weighted by nominal energy. Equal-size packs contribute equally.` At the same nominal voltage this is equal to weighting by Ah. With six equal packs the bank SoC is therefore the ordinary average. At the same nominal voltage, a 400 Ah pack counts twice as much as a 200 Ah pack. The formula is in section 9.

A compact second line shows:

- the SoC range of the packs, in percentage points;
- the largest **cell spread within one pack**, including pack name;
- the highest available pack/probe temperature, including pack name;
- if desired, the DC bus voltage from an explicitly chosen sensor; without that sensor the median of pack voltages, clearly named as such.

### Compact pack row

Each row shows at least:

| Group | Fields |
|---|---|
| Identification | Name, Master label if applicable, availability and age of the data |
| Battery | Small battery shape with SoC percentage and fill |
| Usage | Current in A, Voltage in V and Charging/Discharging/Idle; no DC Power |
| Condition | Cell spread in mV, highest probe temperature and specific alarm status |
| BMS status | Charge ON/OFF, Discharge ON/OFF and Balance ON/OFF, with source meaning according to section 4 |

The same fields are in the same place in every row. At smaller widths, fields wrap to a second line. The name, SoC, current, cell spread and alarm/data status keep the highest priority.

There is no mandatory matrix of all 96 cells on Bank. Those details belong on Overview and on the pack pages. Bank also does not load dozens of hidden history charts.

### Attention without false alarms

An information label such as `Largest cell delta · Pack 03` may point out a conspicuous pack. The label does not claim that this spread is a defect. The red MIN cell border is a relative extreme marking. An alarm additionally gets an explicit alarm text and icon, so that it is not confused with a MIN marking. Any diagnostic warnings must be able to show their rule, present value and limit.

Different pack currents may be compared, but are not automatically marked as poor current sharing. Capacity, SoC, temperature and charging/discharging must remain visible in the assessment. A current share in percent is not shown when the net bank current is almost zero or packs have opposite current directions.

With opposite directions, `Mixed current directions` appears in the bank header/context line; the pack rows concerned each show their own charge or discharge direction.

## 4 Overview

Overview shows **all non-archived packs as detailed battery cards**, based on the Battery Pack Card designated by the user. In principle, use two cards side by side on desktop and one on narrower screens. A third column is allowed only when cell values and labels remain readable. [4]

### Fixed structure of the pack card

1. **Header:** pack name, bus address or Master label, availability, alarm indication.
2. **Battery shape:** vertical SoC fill with percentage; remaining and nominal Ah clearly named.
3. **Measurement tiles:** Voltage, Current, Balance current, Cell delta, Cycles and Last data; no DC Power. Temperatures stay in their own section.
4. **Status labels:** Charge ON/OFF, Discharge ON/OFF, Balance ON/OFF and any BMS alarms.
5. **Cells:** all cells present with cell number and voltage; MIN/MAX marking; summary of minimum, maximum, average and delta.
6. **Footer:** age of the data, runtime if available, relevant source/quality message.

The card on Overview and the card at the top of a pack detail use **the same renderer and the same fields**. The difference is the primary click action and possibly the available width. Two independently maintained designs must not arise.

At the bottom of Overview there is a fixed Color legend with the same color meaning as on Bank and the pack tabs. The legend is outside the clickable pack cards and remains readable without hover or extra action.

### BMS status names and source meaning

The compact labels follow the reference card and use **Charge**, **Discharge** and **Balance**, with **ON**, **OFF** or **UNKNOWN**. Do not use variants such as Charge FET on, Discharge FET on or Balancer idle. [4]

| UI label | Source and meaning |
|---|---|
| Charge ON/OFF | Actual charge MOSFET status from the BMS; ON is not automatically proof that charge current is flowing now |
| Discharge ON/OFF | Actual discharge MOSFET status; the measured Current determines the present current direction |
| Balance ON/OFF | The BMS balance switch: the balancing function is on or off |
| Balance current | Present balancing current in A; separate from the enabled function |
| Balancing state | Present activity, under the normal BMS diagnostics; ON/OFF/UNKNOWN |
| Heater ON/OFF | Include only when a supported and verified source exists |

If the balance switch has not been received, the card shows Balance UNKNOWN. Do not silently use balancing_state as a substitute: those two signals mean different things.

### Cells and temperatures

- Cell voltages are displayed in V with three decimals; spread in mV.
- Cell numbering is explicit and follows the source. No renumbering in order of voltage.
- With 16 cells, 2 × 8 is suitable on a wide card and 4 × 4 on a narrow card. The renderer supports the actual cell count and is not fixed at 16.
- MIN gets a red cell border and red accent at the minimum value; MAX a green cell border and green accent at the maximum value, as in the reference. Both also have the text MIN/MAX; color is not the only cue.
- With equal values, several cells may get the same extreme marking. A missing cell does not count as 0 V.
- MOSFET temperature and external probes are named separately. Missing or unconnected probes are not displayed as 0 °C.
- Wire resistance is shown only when available, with UI label **Wire resistance**. The legend explains that this is balance lead resistance, not internal cell resistance.
- A charge phase such as Bulk/Float may appear only if there is a verified source for it. The Modbus entity catalog examined does not supply that phase; do not derive it from a single voltage. [3]

## 5 Capacity

Capacity uses the clarity of the Marstek Capacity Monitor: one consistent capacity card per pack, a recognizable reference, history and explicit measurement quality. The design remains that of Battery Bank Compact. The Marstek integration is not installed as a runtime dependency. [5]

### Mandatory page structure

1. **Battery bank capacity:** a mandatory aggregation at the top for the whole expected bank.
2. The capacity cards of all packs, each clickable to its own pack tab.
3. **Field legend:** visible English explanation of every capacity field shown.
4. **Color legend:** the same context-bound color meaning as on the other tabs.

### Bank aggregation at the top

| English label | Content |
|---|---|
| Estimated bank capacity | Sum of the current capacity estimates of all expected packs, in kWh |
| Nominal bank capacity | Sum of the nominal pack energy, in kWh |
| Estimate / nominal | Total estimated kWh divided by total nominal kWh, as a percentage; not an average of percentages |
| Estimate availability | Number of packs with a usable estimate / number of expected packs |
| Result date range | Earliest and latest date of all runs that contribute to the pack medians shown |
| Status | Estimated, Provisional or Incomplete |
| Charged energy / Discharged energy | Usage in kWh over the same visible period window and the same DC measurement boundary |
| Data coverage | Coverage of that usage window; a missing record is not zero usage |

The full bank estimate is shown only if all expected packs have a usable result according to the same estimator method. Per-pack calibrations may differ numerically; the method and DC measurement boundary must be comparable. Incompatible calibration periods are not mixed within a pack median.

A missing result gives `Estimated bank capacity —` and Status Incomplete. An optional `Available subtotal · 5/6 packs` is clearly presented as a subtotal; it is not called total bank capacity. A percentage with that subtotal uses only the nominal capacity of the same five packs. The status priority is **Incomplete → Provisional → Estimated**: only with a complete bank is Provisional used, when at least one pack has fewer than three valid runs.

A pack that is offline today may contribute an older valid capacity estimate. The corresponding date range remains visible; the historical estimate is separate from present reachability. Results from different days are not a simultaneous capacity test of the whole bank.

### Capacity card per pack

| Element | Mandatory content |
|---|---|
| Header | Pack name and a direct link to the pack tab |
| Main value | Estimated capacity in kWh: median of up to three valid runs according to the same profile, or `No valid run yet` |
| Provenance | `Estimate based on DC energy and BMS SoC` |
| Reference | Nominal kWh and Ah, with source; percentage of nominal according to the estimate |
| Certainty | Number of valid runs, date of last run and spread between results |
| Usage | Charged energy and Discharged energy in kWh over the chosen usage window; Ah only for separately named BMS capacity data |
| Trend | Real result points over time, with nominal reference line |
| Data quality | Coverage, interruptions, provisional/no result and reason for rejection |

The fill or bar for capacity is labeled Estimate / nominal. It is not visually confused with the present SoC fill. Do not use an additional large green `100% healthy` badge.

The first version shows at least the usage of the past 24 hours and since the start of monitoring, plus the latest capacity results. The detail page contains the full recent result list and monthly totals. This prevents a user from being able to view capacity history only when a browser has been open.

### Historical capacity development (bank and pack)

At the top of Capacity, after the bank aggregation, place a shared period selection **30 days / 90 days / 1 year / Lifetime**, default Lifetime. The selection controls the bank trend and all pack trends. The same selection is in the capacity section of every pack detail. The current main value remains the median of up to three most recent valid runs according to the current profile, regardless of the selected history period. An empty period shows `No capacity results in this period`, not a flat fictitious line.

Show real result points at their actual date, with nominal reference line and, if desired, a separately recognizable median trend. The bank trend uses the sum of the latest available valid pack estimates at each result moment, only if all packs expected at that time have a comparable estimate. Show the age and date spread of the contributions; this is not a simultaneous bank test. A new configuration (addition, removal, replacement, nominal change or incompatible measurement profile) starts a new comparison segment. Do not connect segments as if a change in bank size were wear or recovery. Keep earlier segments visible with configuration and nominal reference. A temporarily offline pack does not change the configuration.

| English label | Content |
|---|---|
| Monitoring since | Start date of reliable data collection; import can move the earliest available date back, with provenance visible |
| First valid capacity estimate | First valid run estimate with date and profile; for the bank the first complete comparable aggregation within the segment |
| Lifetime capacity change | (Current estimate / first comparable valid estimate - 1) × 100%; provisional as long as the current estimate is provisional; no value when the reference is missing or not comparable |
| Lifetime charged energy | Cumulative recorded charged DC kWh since monitoring began |
| Lifetime discharged energy | Cumulative recorded discharged DC kWh since monitoring began |
| Equivalent full cycles | Per pack discharged Ah / nominal Ah within the corresponding nominal configuration; for the bank, per interval the sum of discharged Ah / sum of nominal Ah of the packs expected at that time (parallel bank with equal nominal voltage), added up over the lifetime; with different nominal voltages use an explicit energy-based profile and label it separately |
| Annual capacity development | Per calendar year the first and last comparable estimate, percentage change, number of results and date range; no annualization with insufficient measurements |
| Lifetime accepted runs | Number of valid runs since monitoring began; at bank level explicitly the number of pack runs, not the number of bank tests |

These lifetime fields are independent of the chosen chart window. In addition, show usage and data coverage for the selected period, and keep the existing 24-hour values. For longer usage windows based on daily totals, use complete local calendar days with explicit start/end date; do not present false precision for partial intervals that were not stored. When the bank configuration changes, cumulative recorded energy of packs expected at that time is retained, including packs archived later; show coverage per expected pack time interval and report missing recording. Show EFC as recorded usage, not as the full physical lifetime before monitoring. Keep BMS cycle count separate. In the absence of comparable annual measurement points, `Insufficient results` is shown.

Results and annual summaries are also available on the pack detail. Use local, bounded retrieval/pagination for full history; no unlimited MQTT payload or new external chart dependency. With many measurement points the renderer may simplify the visible chart while preserving extremes and segment boundaries; full results remain available for consultation.

### Different quantities stay separate

| Quantity | UI label | Interpretation |
|---|---|---|
| Nameplate/configured reference | Nominal capacity | Fixed reference for comparison |
| BMS SoH | BMS SoH | Value reported by the BMS |
| Integrated energy over an interval | Discharged energy / Charged energy | Actually calculated from the received DC samples |
| Energy divided by an SoC drop | Estimated capacity | Depends on the quality and calibration of BMS SoC |
| Separately validated capacity test | Capacity test | Present only if such a result including test profile exists |

The automatic estimate may exceed 100% of nominal and is then not capped. That is a reason to look at reference, measurement conditions and SoC; not a reason to correct the data cosmetically.

### Field legend at the bottom of Capacity

The Field legend is directly on the page, not behind a tooltip, menu or collapsible field. It explains every field actually shown. Use the same definitions on the individual pack page. The English texts below form the contract; fields that do not occur on a screen do not need an extra legend item there.

| English label | English definition |
|---|---|
| Estimated bank capacity | Sum of the current capacity estimates for all expected packs. |
| Nominal bank capacity | Combined configured nameplate energy of all expected packs. |
| Estimate / nominal | Estimated capacity as a percentage of nominal capacity; not independently measured SoH. |
| Estimate availability | Packs with a usable estimate compared with all expected packs. |
| Result date range | Earliest and latest dates of all contributing runs; packs were not necessarily measured together. |
| Status | Estimated, Provisional, or Incomplete, according to result availability and contributing run counts. |
| Estimated capacity | Median of up to three valid run estimates based on DC energy and BMS SoC. |
| Nominal capacity | Configured nameplate capacity in Ah and kWh; a fixed reference. |
| Accepted runs | Valid runs used in the estimate, from 1/3 to 3/3; fewer than three is provisional. |
| Last result | End date of the latest accepted run used in the estimate. |
| Result range | Lowest and highest contributing estimates; not a confidence interval. |
| Charged energy | Recorded DC energy entering the pack during the selected period, in kWh. |
| Discharged energy | Recorded DC energy leaving the pack during the selected period, in kWh. |
| Period | Exact time window covered by the usage figures. |
| Data coverage | Share of the selected period covered by valid integration intervals. |
| Measurement gaps | Intervals without sufficient valid samples; missing energy is not assumed to be zero. |
| Start / end SoC | BMS-reported charge percentages at the selected run endpoints. |
| Net discharged energy | Discharged energy minus permitted charging within the run. |
| Run estimate | Net discharged kWh divided by the SoC drop expressed as a fraction. |
| Temperature | Pack-probe temperature during the run; cold results alone do not indicate damage. |
| Discharge current | Pack current during the run, in A, showing the load context. |
| Remaining capacity | Remaining charge reported by the BMS, in Ah; not an independent capacity measurement. |
| BMS SoH | Health value reported by the BMS, separate from the automatic estimate. |
| BMS cycles | Cycle count reported by the BMS. |
| EFC since monitoring | Recorded discharged Ah divided by nominal Ah since monitoring started. |
| Profile | Versioned estimator rules and calibration context. |
| Rejected run | Excluded trajectory with its recorded rejection reason. |
| Capacity test | Separately validated capacity result with its own test profile, if available. |
| Monitoring since | Earliest reliable recorded monitoring date, including verified imported data if available. |
| First valid capacity estimate | First comparable valid estimate and its date. |
| Lifetime capacity change | Percentage change from the first comparable estimate; not an independent health measurement. |
| Lifetime charged energy | Recorded DC energy entering the pack or bank since monitoring began. |
| Lifetime discharged energy | Recorded DC energy leaving the pack or bank since monitoring began. |
| Equivalent full cycles | Recorded discharged Ah relative to nominal Ah, accumulated across applicable configuration intervals; not the BMS cycle counter. |
| Annual capacity development | First and last comparable estimates within each calendar year, with change and run count. |
| Lifetime accepted runs | Total accepted pack runs; bank count is not a count of simultaneous bank tests. |
| Configuration segment | Period with comparable pack membership, nominal reference and estimator profile. |
| Imported history | Historical data reconstructed from verified Home Assistant records, with provenance and coverage. |

## 6 Detail tab per pack

The vertical order is binding:

1. Detailed pack card in Battery Pack Card style.
2. History of current and voltage, with additional electrical/thermal diagnostics.
3. Capacity analysis and usage of this pack.
4. All available BMS details and settings from the current dashboard.
5. A visible legend with color meaning and the relevant field definitions.

### History with Victron as functional reference

The reference is the readability of Victron time series: clear quantities, equal time windows, uncluttered lines and explanatory context. It is not a requirement to replicate the entire VRM portal or all zoom interactions. [6]

Mandatory:

- pack current in A;
- pack voltage in V;
- SoC in %;
- cell spread in mV or V with explicit unit;
- minimum and maximum cell voltage in V;
- available pack probes and MOSFET temperature in °C, recognizably named.

Current in A and Voltage in V get separate charts with the same time period. There will be no DC power chart in W or kW, not even as an optional extra. In the capacity section, use kWh for energy and A for the load context.

**Proposal for v1:** 24 hours by default; one small selection `6 hours / 24 hours / 7 days` for this section. For this, the local module may create and configure native history cards through the documented card helpers. Native cards remain responsible for drawing and fetching the history. If a supported HA version does not reliably support the helper route, fixed native 24-hour cards keep working and the limitation is documented. [9]

Use at most the number of entities per history card supported by HA; the current documentation states eight. For deeper cell analysis, show min/max and delta by default, plus at most a limited selection of cells per chart. Do not put all 16 or 96 cells in one native card. [10]

Older data may come from aggregated statistics. Use the source/resolution information that the native card actually makes available. Otherwise state at the historical window that older data may come from aggregated hourly statistics. Name an exact resolution only when it is demonstrably known; do not read private card internals for this. An hourly average is not a complete record of short current peaks. Missing history appears as no data or as an interruption. An old value must not be presented as a new measurement.

### Capacity details

Below the history are the same capacity card and the same calculation results as on Capacity, supplemented with:

- result list with start/end time, start/end SoC, measured energy in kWh, derived estimate, temperature and current in A;
- valid/invalid/provisional with a specific reason;
- comparison with the nominal reference and, if present, the pack's own recorded initial measurement;
- usage per month and since monitoring began;
- BMS cycles separate from any calculated equivalent full cycles;
- configured measurement profile version and start of data collection.

The trend shows only actual measurement/estimate moments. Do not derive daily points from one result that is months old. If a line connects points, it is clear that this is a visual connection and not a measurement on all days in between.

### BMS details and settings

Use the existing entity and register catalog as the source. The coding agent checks the inventory against the current checkout and supplies a coverage list on delivery. No existing setting may be lost because of the new design. All settings and diagnostics are displayed directly, grouped under fixed English headings. No dropdown, accordion, collapsed section, details element, hidden settings panel or mandatory extra click.

Logical groups are identification/diagnostics, charging and discharging, balancing, SoC/capacity settings, voltage limits, current limits, temperature limits and other supported functions. Show only functions that are actually supported, but when an expected value is missing, state why it is not available.

In passive listening, for example, device information and extra temperature channels may be missing because the master does not request them over the bus being listened to. The dashboard then shows `Not received from this source`; it does not switch on active polling after all to fill a screen field. [2]

Use native Entities cards and their normal controls where possible. The settings are below the capacity analysis and may make the pack page longer; normal vertical page scrolling is the intended operation. The first version does not have to build a new BMS editor, advice function or automation for settings. The design example shows all inventoried fields; unavailable values are shown as Not received with the unit and are not replaced by fictitious safety limits.

### Settings in one column and recognizable BMS labels

All settings groups and diagnostics are **below one another in one column**, also on tablet and wide desktop screens. Section headings remain allowed and all rows are directly visible. There are no two lists, settings cards or groups placed side by side. Within one row, the label block is on the left and the corresponding value or existing control on the right; this is one setting, not a second settings list.

Every settings row contains two linked names: a readable English main name and below it a secondary label in the form `BMS: <app-label>`. The secondary text uses the secondary theme color, is slightly smaller than the main name and keeps at least 4.5:1 contrast on the actual surface. Do not use low opacity that makes the text unreadable in dark mode. Long names may wrap; on narrow screens the value may move below the label block, without horizontal scrolling or a truncated recognition name.

The link runs through the fixed Source key from the settings inventory, never through the position in a list or a guess based on an abbreviation. The app name is recognition text; it does not change any register, entity, unit, value or existing write restriction. Protection threshold, recovery threshold, delay and recovery time remain separate settings. The row for cell overvoltage protection must therefore not get the recovery label.

For each setting, record `label`, `bms_label`, `bms_label_source` and where necessary `bms_label_profile` in the existing local metadata. A profile describes the verified app/software and model family; it is no guarantee that every firmware version uses the same text. Use the confirmed label from the chosen profile. If no app name has been confirmed, show `BMS label not verified` as secondary text and keep the readable main name; do not invent an abbreviation. In case of a confirmed deviation, only the label profile may be adjusted, without changing the source link.

Use native HA controls where possible. If a native entity row does not support a free secondary recognition label, only the presentation row is made in the existing local module and the existing HA control route is retained. Do not add an extra HACS project, DOM hack or custom BMS write route for this.

### Verified settings inventory

The source basis examined contains 34 settings on the existing dashboard and three additional switches in the register catalog: **37 settings in total**. All 37 get a directly visible row with the full English source name and the corresponding secondary BMS app/software label. In addition, the 12 existing diagnostic and nameplate fields remain visible. [1][3]

| Group | Source key | English label | BMS sublabel | Unit |
|---|---|---|---|---|
| Basic switches | `charging_switch` | Charging | Charge | — |
| Basic switches | `discharging_switch` | Discharging | Discharge | — |
| Basic switches | `balance_switch` | Balancing | Balance | — |
| Basic settings | `smart_sleep_voltage` | Smart sleep voltage | Vol. Smart Sleep | V |
| Basic settings | `balance_trigger_voltage` | Balance trigger voltage | Balance Trig. Volt. | V |
| Basic settings | `balance_starting_voltage` | Balance starting voltage | Start Balance Volt. | V |
| Basic settings | `max_balance_current` | Maximum balance current | Max Balance Cur. | A |
| Basic settings | `cell_soc100_voltage` | Cell voltage at 100% SoC | SOC-100% Volt. | V |
| Basic settings | `cell_soc0_voltage` | Cell voltage at 0% SoC | SOC-0% Volt. | V |
| Basic settings | `cell_request_charge_voltage` | Charge voltage request | Vol. Cell RCV | V |
| Basic settings | `cell_request_float_voltage` | Float voltage request | Vol. Cell RFV | V |
| Safety thresholds | `cell_voltage_undervoltage_protection` | Cell undervoltage protection | Cell UVP | V |
| Safety thresholds | `cell_voltage_undervoltage_recovery` | Cell undervoltage recovery | Cell UVPR | V |
| Safety thresholds | `cell_voltage_overvoltage_protection` | Cell overvoltage protection | Cell OVP | V |
| Safety thresholds | `cell_voltage_overvoltage_recovery` | Cell overvoltage recovery | Cell OVPR | V |
| Safety thresholds | `power_off_voltage` | Power-off voltage | Power Off Vol. | V |
| Safety thresholds | `max_charge_current` | Maximum charge current | Continued Charge Curr. | A |
| Safety thresholds | `charge_overcurrent_protection_delay` | Charge overcurrent delay | Charge OCP Delay | s |
| Safety thresholds | `charge_overcurrent_protection_recovery_time` | Charge overcurrent recovery time | Charge OCPR Time | s |
| Safety thresholds | `max_discharge_current` | Maximum discharge current | Continued Discharge Curr. | A |
| Safety thresholds | `discharge_overcurrent_protection_delay` | Discharge overcurrent delay | Discharge OCP Delay | s |
| Safety thresholds | `discharge_overcurrent_protection_recovery_time` | Discharge overcurrent recovery time | Discharge OCPR Time | s |
| Safety thresholds | `short_circuit_protection_delay_us` | Short-circuit protection delay | SCP Delay | µs |
| Safety thresholds | `short_circuit_protection_recovery_time` | Short-circuit recovery time | SCPR Time | s |
| Safety thresholds | `discharge_overtemperature_protection` | Discharge overtemperature protection | Discharge OTP | °C |
| Safety thresholds | `discharge_overtemperature_protection_recovery` | Discharge overtemperature recovery | Discharge OTPR | °C |
| Safety thresholds | `charge_overtemperature_protection` | Charge overtemperature protection | Charge OTP | °C |
| Safety thresholds | `charge_overtemperature_protection_recovery` | Charge overtemperature recovery | Charge OTPR | °C |
| Safety thresholds | `charge_undertemperature_protection` | Charge undertemperature protection | Charge UTP | °C |
| Safety thresholds | `charge_undertemperature_protection_recovery` | Charge undertemperature recovery | Charge UTPR | °C |
| Safety thresholds | `power_tube_overtemperature_protection` | MOSFET overtemperature protection | MOS OTP | °C |
| Safety thresholds | `power_tube_overtemperature_protection_recovery` | MOSFET overtemperature recovery | MOS OTPR | °C |
| Safety thresholds | `cell_count` | Cell count | Cell Count | — |
| Safety thresholds | `pack_capacity_setting` | Pack capacity | Battery Capacity | Ah |
| Additional BMS switches | `smart_sleep_switch` | Smart sleep | Smart Sleep On | — |
| Additional BMS switches | `disable_pcl_module_switch` | Disable PCL module | Disable PCL Module | — |
| Additional BMS switches | `timed_stored_data_switch` | Timed stored data | Timed Stored Data | — |

The BMS sublabels use the reference profile `jk_pb_app_onvolt_2025_06`, based on the original JK app screens in the OnVOLT manual, pages 6 and 7. The core labels are also shown in JK-BMS-MONITOR 2.8.0 in the Gobel documentation. The names from this profile are recognition labels; the user's own app/firmware version must be linked to the matching profile during implementation. The unit is shown with the value and is not repeated in the sublabel. [12][13]

The three Additional BMS switches are extra compared with the existing Controls section. In passive listening these values are not received in the version examined; show the rows with `Not received · Passive listening`. `Power-off voltage` is the exact name of a voltage setting in V and is retained; this is not a DC power field.

| Group | English label | Unit |
|---|---|---|
| Diagnostics | State of health | % |
| Diagnostics | Cycle count | — |
| Diagnostics | Cycle capacity | Ah |
| Diagnostics | Remaining capacity | Ah |
| Diagnostics | Nominal capacity | Ah |
| Diagnostics | Runtime | s |
| Diagnostics | Cells present | — |
| Diagnostics | Alarm bits | — |
| Nameplate | Model | — |
| Nameplate | Hardware version | — |
| Nameplate | Software version | — |
| Nameplate | Serial number | — |

Also show Mode, Basic writes, Safety writes and Last seen. The settings groups have fixed headings and all rows are open. Data not received is marked as such; missing functions do not silently become OFF. The final implementation automatically includes additional supported settings from newer catalog versions through metadata.

The compact card uses the reference labels Charge/Discharge/Balance; the full settings keep the catalog names Charging/Discharging/Balancing. This keeps both the recognizable card and the source settings identifiable.

## 7 Design and theme

### Visual reference

The designated [Battery Pack Card screenshot](https://raw.githubusercontent.com/SvenHamers/battery-pack-card/main/screenshot.png) is the reference for battery shape, information grouping, rounded surfaces, subtle borders and color accents. The [stacked variant](https://raw.githubusercontent.com/SvenHamers/battery-pack-card/main/docs/stacked-pack-card.jpg) is the reference for the compact stacking on Bank.

The card examined uses partly HA theme values and partly fixed colors/dark surfaces. This leads to an additional design requirement: Battery Bank Compact must explicitly make all surfaces and text colors follow the active HA theme. The visual reference is not proof that the existing card already meets this requirement. [4]

### Color meaning

| Part | Accent family | Use |
|---|---|---|
| Voltage | Amber, reference `#ffc107` | Icon, accent line or chart |
| Current | Blue, reference `#42a5f5` | Icon, accent line or chart |
| Charge/Discharge ON | Green, reference `#4caf50` | BMS status ON, not automatically the present current direction |
| Discharge direction | Orange, reference `#ff9800` | Optional direction accent at Current; text DISCHARGING remains visible |
| Balance current | Purple, reference `#ab47bc` | Balancing current in A |
| Cycles/usage | Cyan, reference `#00bcd4` | Secondary accent |
| Unknown/offline | Neutral grey | With explicit text label |
| Minimum cell | Red, reference `#ef5350` | Cell border and MIN value; relative extreme, not an alarm classification |
| Maximum cell | Green, reference `#4caf50` | Cell border and MAX value; relative extreme, not a health judgement |
| Alarm | HA error color, red family | Explicitly labeled alarm badge with icon, distinct from the cell border |

These are recognition colors, not an obligation to use exactly the same hex value for small text on every theme. Primary numbers stay in the normal HA text color. In light mode, amber, cyan and green in particular must keep sufficient contrast; darker accents are allowed.

### Visible legend on every tab

Bank, Overview, Capacity and every pack tab end with **Color legend**. It is directly on the page, not in a tooltip or collapsible menu. A color gets its meaning together with its context and text label. Use at least:

| Legend item | English explanation |
|---|---|
| MIN · red cell border | Lowest cell voltage in this pack. |
| MAX · green cell border | Highest cell voltage in this pack. |
| Voltage · amber | Voltage measurements; the accent is not an alarm threshold. |
| Current · blue | Current in A; positive means charging, negative means discharging. |
| Balance current · purple | Actual balancing current in A. |
| Capacity / cycles · cyan | Capacity estimates, energy or cycle information, as labeled. |
| ON · green status badge | Reported BMS function or MOSFET state is on. |
| OFF · grey status badge | Reported BMS function or MOSFET state is off. |
| UNKNOWN / stale · grey | The value is not known or is no longer current. |
| Alarm · red labeled badge | An actual reported alarm or a configured alarm condition. |

Add the fixed explanation: `MIN and MAX identify relative cell voltages. Alarms have a separate labeled indicator.` With equal extremes, all cells concerned are marked; if all valid values are equal, show MIN = MAX as text without contradictory alarm-like color surfaces.

The legend of Bank additionally contains the bank SoC explanation from section 3. Capacity additionally has the full Field legend from section 5. Pack detail contains the meaning of Charge, Discharge and Balance and the capacity fields used. Legends use the same color variables as the actual values and adapt to light/dark.

### Theme contract

- The default is **following the active Home Assistant theme**. Using only `prefers-color-scheme` is insufficient.
- HA explicitly dark with a light OS stays dark, and vice versa.
- A theme change works without reloading the dashboard.
- Titles, section headings, paragraphs, definition lists, table cells, values, control text and secondary BMS labels explicitly get the correct local theme text color or inherit it within the custom component. A general host rule for, for example, `h2`, `h3`, `dt` or `p` must not cause black text on a dark surface. Scope these rules to the custom component; do not change the rest of Home Assistant.
- Use semantic HA tokens where available, with suitable fallbacks for the supported minimum version. HA documents both semantic tokens and existing theme variables for this. [11]
- No mandatory extra theme, `card-mod`, global CSS overrides, external fonts or CDN stylesheets.
- The real dashboard version has no mandatory light/dark switch of its own. A switch in the design example is intended solely for assessing the design.

Proposed local token layer:

| Local token | Source/fallback |
|---|---|
| `--bbc-background` | HA page background, compatible with `--primary-background-color` |
| `--bbc-surface` | HA card surface, `--ha-card-background`, `--card-background-color` |
| `--bbc-text` | Semantic primary text, fallback `--primary-text-color` |
| `--bbc-text-secondary` | Semantic secondary text, fallback `--secondary-text-color` |
| `--bbc-border` | HA card/divider border |
| `--bbc-inset` | Subtle, theme-derived variant of the card surface |
| `--bbc-radius` | HA card radius, otherwise 12 px |
| `--bbc-selection` | Active HA selection/primary color |
| `--bbc-warning` / `--bbc-error` | Semantic HA status colors with tested fallbacks |

### Readability and operation

Use tabular figures for values, consistent decimals, explicit units and locale-dependent number notation. Normal text aims for at least 4.5:1 contrast. Information is not conveyed by color alone. All navigation is reachable by keyboard, focus remains visible and mobile touch targets are approximately 44 px.

No continuous blinking or current animations. Respect reduced motion. The dashboard must remain usable at 200% zoom. There is no horizontal overflow of the page; the native tab strip may use its own supported behavior.

## 8 Packs and data contract

### Discovery and lifecycle

Use the backend pack registry and the existing jkbms2mqtt discovery. The frontend must not search all HA states with a regex on every render.

Distinguish between:

- **known:** a physical pack with a permanent identity and possibly history;
- **expected:** should currently count in the bank;
- **current:** supplies sufficiently recent and valid data;
- **archived:** explicitly taken out of the active bank, history retained.

A temporarily offline pack stays in the tab strip and overviews. Automatic transport discovery must not delete history. The passive implementation examined can drop a pack that has been silent for a long time from the active discovery set; the new dashboard therefore needs a permanent catalog alongside that transport set. [2]

A new pack appears after discovery, configuration regeneration and dashboard refresh without manually adding YAML or entity IDs. The coding agent must test and describe the specific HA refresh behavior. Immediate tab adjustment in a browser that is already open is not promised unverified.

A bus address is not sufficient proof of physical identity. On address migration an explicit link is kept. A new physical pack at an old address gets a new history identity. Use a reliable serial number source if available, otherwise a permanent configuration ID. Never merge history automatically on the basis of approximately the same SoC or voltage.

This applies both to the project's own capacity storage and to the native HA history. A new `pack_id` does not by itself separate the Recorder history of an existing `sensor.bms_<address>_*`. The migration path must therefore also handle MQTT unique IDs, HA entity links and any statistics. For a replacement pack a new historical source binding begins; the old one stays with the archived pack. Use supported migration/registry facilities, no undocumented direct SQL changes to HA. As long as a historical source binding has not been reliably established, show that history as not linked. Without a reliable physical serial number source, replacement at the same address requires an explicit registration action; automatic recognition is not promised.

### Proposed manifest

The schema below is a new design contract, not a claim that it already exists in jkbms2mqtt. The exact storage form may follow the repository.

```yaml
schema_version: 1
dashboard:
  title: Battery Bank Compact
  slug: battery-bank-compact
packs:
  - pack_id: p001
    name: Pack 01
    bus_address: 0
    role: master
    expected: true
    archived: false
    cell_count: 16
    nominal:
      capacity_ah: 314
      voltage_v: 51.2
      source: installation_config
    route: /battery-bank-compact/pack-p001
    entities:
      voltage: sensor.bms_0_total_voltage
      current: sensor.bms_0_total_current
      # DC power may be used internally by the backend, but has no UI field.
      soc: sensor.bms_0_state_of_charge
      soh_reported: sensor.bms_0_state_of_health
      last_seen: sensor.bms_0_last_seen
    capabilities:
      cell_voltages: true
      wire_resistance: true
      charge_phase: false
```

The generator fills in the full mapping from the central entity catalog. Default entity IDs are only the default: renamed entities must work through a registry link or an explicit override. Never use the visible pack name as a technical key. Settings metadata contains the read-only entity, any control entity, unit, minimum, maximum, step size, type, write tier and support.

### Availability and freshness

Every important field has a value, a source and a time/quality. `unknown`, `unavailable`, missing and stale are not replaced by zero.

Use one coherent freshness policy in backend and frontend. Availability of the source immediately takes precedence for the usability of current data; the frontend does not extend a measurement that the backend has expired. In passive listening, a pack availability of `offline` usually means `No recent bus data`, with the age alongside. A time limit alone does not prove physical unreachability. The current passive configuration has a default `stale_after_s` of 15 seconds; align the UI with the source configuration actually set. [2]

In addition, derive the expected full realtime cycle T from the source configuration or a verified observation, per pack if necessary. Record that value. A configurable additional silence phase may be called `Not seen for a long time`, for example after `max(300 seconds, 10 × T)`, but does not make the measured value valid again. These limits are UI/data quality settings, not battery limits.

For energy integration a separate, stricter maximum sample distance applies, default `3 × T`; an interval above that is a measurement gap. The chosen T and limits are in the measurement profile. Without sufficient substantiation of T, no reliable capacity run is accepted yet.

Important rules:

- A bridge that is still connected does not automatically make all packs current.
- A missing cell can make the cell analysis incomplete while present current and voltage are still usable. Completeness is also determined per quantity.
- Old measured values may remain visible, dimmed and with their age, but do not count as current values.
- The UI also updates time labels precisely when no new measurements come in.
- An old valid capacity result remains visible with its measurement date, also when the pack is offline today.

## 9 Bank calculations

The following formulas apply to the intended parallel pack bank. A different electrical topology requires an explicitly different aggregation profile.

| Quantity | Rule |
|---|---|
| Current | Sum of current pack currents |
| Energy usage | Sum of pack kWh over the same time window and the same DC measurement boundary; coverage explicit |
| Voltage | Explicit bus voltage sensor, otherwise median of pack voltages with that label |
| Nominal energy | Sum of `nominal Ah × nominal V / 1000` |
| Bank SoC | `sum(SoC_i × nominal_energy_i) / sum(nominal_energy_i)` |
| SoC spread | Highest minus lowest current SoC, in percentage points |
| Largest cell spread | Maximum of the spread within each individual pack |
| Highest pack temperature | Maximum of valid external pack probes; name MOSFET separately |

Negative current means discharging in the jkbms2mqtt data examined. Normalize a deviating source once in the backend and keep labels, arrows, colors, charts and integrals consistent after that. Any internal power signal follows the same sign, but is not made visible. [3]

Complete totals require current data from all **expected** packs for that quantity. When data is missing, the complete total is unknown. A measured subtotal may be visible alongside, with for example `5/6 packs`. An offline pack must not silently disappear from the denominator.

The nominal reference preferably comes from recorded pack metadata. BMS-configured capacity remains visible separately. A difference between the two is named; the dashboard does not correct or overwrite the BMS. Missing nominal metadata does not silently result in equal weighting.

Mixed current directions are named, also when the net bank current is almost zero. Use an explicit small presentation threshold for the text Idle; do not silently apply that threshold to the energy accounting.

Calculation example for the illustration: `314 Ah × 51.2 V = 16.0768 kWh` nominal per pack; six identical packs together `96.4608 kWh`. That is not a measured usable capacity and not a promise about AC energy after inverter losses.

## 10 Capacity calculation and storage

### Location of the calculation

The calculation runs in the existing jkbms2mqtt backend, also when HA or a browser is not showing the dashboard. It uses coherent realtime frames of current, voltage and SoC. No calculation from incidental, separate browser updates.

**Proposal for storage:** a small SQLite database via the Python standard library in the existing persistent add-on storage. This is not a new database server or extra installation. Store counter states, quality segments, daily totals, capacity runs and the pack identity. An existing equivalent durable storage facility in the project may be reused.

The database has a schema version, transactions, a backup/migration path and documented retention. Capacity results and monthly/daily totals are kept until explicit archiving/deletion. Do not keep an unlimited copy of every raw frame solely for the UI. A crash loses at most the documented checkpoint interval; recovery must not cause double counting or fictitious energy.

The rolling 24-hour window needs finer storage than daily totals. For example, keep the last 48 hours in minute windows with charged/discharged energy, Ah and coverage. Present the last 24 hours up to the last completed minute, with the actual end time. Timestamps are stored in UTC and displayed in the configured HA time zone; calendar day totals take account of days of 23 or 25 hours at a daylight saving time change.

Publish compact summaries and a bounded recent result list through the existing MQTT/HA route. Large result arrays must not end up in Recorder again with every current update. Separate rapidly changing live sensors from rarely changing result metadata.

### Retention policy and optional historical import

Keep minute aggregates for at least 48 hours; keep daily and monthly totals, cumulative integrals, accepted and rejected runs including measurement conditions, profile, identity, coverage and configuration history indefinitely until explicit deletion. Archiving a pack keeps the history. HA Recorder retention determines only the available native detail charts, not the project's own capacity and usage history. Make backup and restore of the local storage part of the existing add-on procedure.

Provide an optional one-time, repeatable import of existing HA Recorder history through supported HA interfaces. No direct database changes. First a dry run with chosen pack identity, entity mapping, period, source resolution, coverage, overlap and expected numbers of valid/rejected runs; store only after explicit confirmation. Only sufficiently fine-grained, temporally coherent V/I/SoC data with demonstrable physical identity and a compatible measurement profile may yield capacity runs. Apply the same quality rules as for live monitoring; hourly averages or missing samples must not be presented as complete realtime frames. Aggregated energy data may be imported separately as usage if measurement boundary, period, identity and counter semantics are reliable; a capacity result does not automatically follow from that.

Store source, import date, original timestamps, profile and data coverage. Import is transactional, idempotent and deduplicates overlapping intervals with existing live storage; no double counting of energy or runs. In case of conflicts the reliable existing live record wins; report excluded intervals. Import must not change BMS settings, interrupt live monitoring or reconstruct history that is not available. With insufficient source data the original monitoring start remains visible. No new external runtime dependencies.

### Measured usage

For negative current when discharging:

```text
discharged_Ah = integral(max(-I, 0) × dt) / 3600
charged_Ah = integral(max( I, 0) × dt) / 3600
discharged_kWh = integral(max(-V × I, 0) × dt) / 3 600 000
charged_kWh = integral(max( V × I, 0) × dt) / 3 600 000
```

`dt` is in seconds. Use the validated signed power value from the same frame or the product V × I, with recorded provenance. Use a suitable trapezoidal integration; split intervals at a sign change so that charging and discharging do not cancel each other out.

Duplicate and non-increasing timestamps are not counted again. No extrapolation over measurement gaps, source changes or restarts. Keep the measured partial energy and the missing coverage. A measurement gap is not zero usage.

A short restart below the maximum sample distance also makes a capacity run incomplete when the interval across that restart has not been reliably recorded. The quality check must not accept it after all merely because the clock distance is smaller than `3 × T`. Samples that have been completely and demonstrably recovered may be included according to a tested recovery rule.

Calibration of a current offset is done only explicitly and is recorded. A visual idle threshold must not remove small currents from the integration. Counter resets of the BMS do not reset the project's own durable integrals.

Optionally calculated equivalent full cycles get the label `EFC since monitoring` and the fixed definition `discharged Ah since monitoring / nominal Ah`. Show this next to, not instead of, the cycles reported by the BMS. The meaning of the BMS counter for cumulative cycle capacity must first be verified before it is used as a basis.

### Automatic capacity estimate

The Marstek monitor uses DC energy and SoC runs to approximate capacity. Battery Bank Compact adopts the principle and the understandable presentation, with its own explicitly versionable algorithm for this JK BMS data. [5]

**Proposed profile `soc_dc_estimate_v1`:**

1. Observe natural charge/discharge runs. The dashboard does not start a forced discharge test and does not change charge limits.
2. A candidate starts at a reliable high SoC point of at least 95% and reaches at most 15%; the total drop is at least 80 percentage points.
3. Determine the end point at the minimum reached, with the last valid sample of the minimum plateau before recharging. Store this as one snapshot of time, SoC, cumulative charged/discharged Ah and kWh and quality status. A recovery of 3 percentage points confirms the end. The energy charged after that no longer belongs to the completed run.
4. Integrate charged and discharged energy separately between start and chosen end point. Charging within that interval may amount to at most 0.5% of the nominal pack energy; subtract this small part. A larger intermediate charge run makes the candidate unsuitable for this profile.
5. Accept no measurement gaps above the profile limit, unexplained SoC resets, time jumps or incompatible source data. Store rejected candidates with their reason.
6. Calculate `estimated full kWh = net discharged kWh / (SoC drop / 100)`. Also store the energy actually measured; it is not replaced by the estimate.
7. Show the median of the last up to three valid results of the same measurement/calibration profile. With one or two results the status reads `Provisional · 1/3` or `Provisional · 2/3`. Show the date of the last included run and min/max spread. After a profile change, older results remain available with their own profile; they are not silently mixed into the new main value.
8. Store temperature and load characteristics. Do not correct automatically for cold and do not automatically infer a defect from a winter drop.

These are proposed software selection criteria. They are not a capacity test protocol validated by the battery manufacturer. The coding agent must test the profile with repeatable data and document the exact handling of plateaus, reversals, restarts and SoC jumps.

An SoC jump detector must allow normal integer rounding and reject pronounced jumps when they do not match the integrated Ah and the time distance. Make tolerances configurable, version them and test both normally quantized SoC and reset cases. Do not use a comparison that rejects every normal step of 1 percentage point.

If SoC is updated less often than current and voltage, assess a jump over the relevant SoC update interval. A suspicious SoC jump makes the candidate unsuitable for the estimate; the received current/voltage measurements and their usable partial energy are not automatically invalid because of that. The recharge tolerance of 0.5% is also a configurable quality rule of the profile.

Calculation example: from 95% to 15% with 12.60 kWh net measured discharge gives `12.60 / 0.80 = 15.75 kWh` estimated full capacity. Relative to 16.0768 kWh nominal, that is rounded **98.0% according to this estimate**. The UI does not call this an independently measured SoH.

Without a suitable wide discharge run, usage, BMS SoH and nominal capacity remain available; the estimate gets the text `No valid run yet`. No invented 100% appears.

### Independent capacity tests

If a separately validated capacity test becomes available later, it is stored as a different result type with its own start/end criteria, measurement boundary, temperature, load, date and method. Such a result must not be silently mixed into the same series as the automatic SoC estimate.

A factory warranty limit, linear aging line or fixed Marstek reference does not automatically belong to this self-built bank and is not adopted.

## 11 Settings and write authorization

The current code has permanent read-only settings and corresponding control entities. The write tiers and operating mode remain leading. The existing passive mode is receive-only and does not allow writes. [1][3]

A setting is editable only if **all** conditions are true:

1. The current user is allowed to operate the HA control concerned.
2. The bridge explicitly reports active polling with write support.
3. The required basic or safety tier is explicitly `on`.
4. The intended pack and the control entity are available and the necessary data is current.
5. The input satisfies the existing register validation.

With `off`, `unknown`, `unavailable`, a missing tier or passive listening, the read-only value appears with the reason. An unknown permission sensor must not make both the read-only row and the control row disappear.

The frontend never sends an MQTT `/set` message directly. Use only the existing Home Assistant control entities and the existing backend validation. That backend keeps rejecting every forbidden write, also when someone bypasses the UI.

The dashboard never enables write tiers itself, does not change topology and does not choose recommended BMS limits. Existing confirmation or validation for safety settings is retained. Every change shows the read-back result or the error; a command merely sent is not proof that the BMS has applied it.

## 12 Technical structure and maintenance

### Responsibilities

| Layer | Responsibility |
|---|---|
| Existing jkbms2mqtt source layer | Frames, protocol, identity, availability and existing write checks |
| Backend extension | Permanent pack catalog, usage integrals and capacity results |
| Dashboard generator | Native views, order, explicit mappings, settings and resources |
| One local JS module | Battery presentation, capacity presentation, theme adaptation and limited navigation/history adapter |
| Native Home Assistant | Tab strip, ordinary history, Entities controls, Recorder and access model |

Proposed card name: `custom:battery-bank-compact-card`, with render modes for bank, pack, capacity and possibly the small history adapter. One module may register several small custom elements if that makes the code clearer. One file for distribution does not mean that the source code must be one large unstructured file.

### Dependency budget

Must be present: Home Assistant, the existing MQTT route and jkbms2mqtt. For the base version:

- zero additional mandatory HACS cards;
- no mandatory Mushroom, stack-in-card, entity-progress-card, card-mod or auto-entities;
- no mandatory ApexCharts, Plotly, Grafana or InfluxDB;
- no cloud or CDN requests during use;
- no mandatory separate frontend framework for this small card;
- no private HA import paths, DOM scraping or shadow DOM hacks.

The existing dashboard generator already uses some external cards. The new generator must not accidentally carry over those dependencies. The old dashboard may exist alongside the new one during introduction; the user does not have to remove existing cards to use Battery Bank Compact. [1]

For the look, the coding agent may build a small renderer itself or adopt relevant parts of the MIT-licensed Battery Pack Card selectively and pinned. On adoption, copyright and license are retained. The whole upstream card, including unneeded editors, automations or extra functions, does not automatically become a new dependency. [4]

If a chart function is requested later that native HA does not reasonably offer, a concrete trade-off must first be made between one well-maintained, pinned chart dependency and extra custom code. The base assignment does not add that dependency in advance.

### Versions and installation

- Deliver the module and the generated dashboard configuration together with an explicit version.
- Use a version/hash in the local resource URL for predictable cache refresh.
- Pin any build dependencies and use a lockfile. Runtime files are bundled locally.
- Choose and document a supported HA minimum version based on APIs actually used and test results. An old minimum version of the add-on is not proof that new frontend functions work on it.
- Test the minimum version and the current stable version; document the result and relevant limitations.
- Generate only files that the new dashboard manages. Do not overwrite a manual dashboard or general HA configuration without a targeted, verifiable change.
- Write new files atomically and keep a rollback to the previous resource/configuration version.
- Document how the existing and new dashboard variants are chosen. A first installation may have a one-time HA configuration step; ordinary pack discovery requires no manual work after that.
- No automatic downstream updates without review of the change. A small local component limits dependencies, but still requires its own maintenance when relevant HA changes occur.

### Performance and storage

- The Bank page fetches only current values and small summaries.
- Only the active detail view loads heavy history; subscriptions are cleaned up on leaving.
- Redraw only when relevant entities, the theme or the local display state change.
- An update of an unrelated lamp must not rebuild all cell cards.
- Do not silently change the global Recorder retention or exclusions. Report when desired history is missing.
- Keep gross DC energy and any AC/Victron data separate. No loss calculation without two explicit measurement boundaries that match in time.
- No new notification automations in the base; present existing alarms and missing data in the dashboard.

## 13 Acceptance criteria

The coding agent delivers a short outcome per criterion and evidence for the risky calculation and lifecycle cases. Avoid tests that only repeat the same implementation in other words.

| ID | Behavior to be proven |
|---|---|
| NAV-01 | Bank, Overview and Capacity are always the first three tabs in the correct order |
| NAV-02 | For each known non-archived pack there is one visible detail tab |
| NAV-03 | Clicking the same pack on all three overview tabs opens exactly the same detail route |
| NAV-04 | Deep link, reload, browser back and name change keep the correct pack identity |
| DISC-01 | 0, 1, 6 and more packs work; new pack appears without manual YAML |
| DISC-02 | BMS_0 works and is not renumbered to BMS_1 |
| DISC-03 | Offline pack keeps its tab, name and history; complete bank totals report incompleteness |
| DISC-04 | Address migration and physical replacement keep the correct separation in capacity and HA Recorder/statistics; unknown source binding is not shown as correct history |
| DATA-01 | Missing/stale values never appear as 0, healthy or current |
| DATA-02 | Expected packs do not disappear from the denominator of totals; subtotal is explicit |
| DATA-03 | Sign of current, weighted SoC, voltage, energy and cell spread follow the formulas; weighting is explained in the legend |
| DATA-04 | Variable cell counts, equal extremes and missing cell measurements render correctly |
| VIS-01 | Bank compact, Overview and pack detail demonstrably share the same design language |
| VIS-02 | HA light, dark and a custom theme work; HA choice wins over a differing OS choice |
| VIS-03 | Theme change works live; amber/cyan/SoC text keep readable contrast |
| VIS-04 | 360 px mobile, tablet and 1440 px desktop have no horizontal page overflow |
| VIS-05 | Keyboard, focus, 200% zoom and reduced motion are usable |
| VIS-06 | All of the dashboard's own texts are English; native HA components are validated in English with profile language English, without a private locale hack |
| VIS-07 | Every tab ends with a visible Color legend; red MIN and green MAX are recognizable with text and separate from alarm badges |
| VIS-08 | Titles, section headings, ordinary text, values and BMS sublabels remain readable in forced light, forced dark and HA follow mode; differing host or OS colors do not leak into the component |
| UI-01 | No visible DC W/kW tile, tooltip or chart; DC current in A and energy in kWh, with V/Ah where appropriate |
| UI-02 | Charge, Discharge and Balance use ON/OFF/UNKNOWN with the correct source semantics; an unknown value does not become OFF |
| HIST-01 | Current and voltage are separately readable and use the same time window |
| HIST-02 | No history card exceeds the supported entity limit; aggregation is clear and an exact resolution is shown only when it is known |
| CAP-01 | Known synthetic V/I runs yield correct charged/discharged Ah and kWh, also with a sign change |
| CAP-02 | Duplicate samples, time jumps, measurement gaps, restarts and counter resets do not lead to double counting |
| CAP-03 | The example of 12.60 kWh over 80 percentage points yields a 15.75 kWh estimate |
| CAP-04 | No valid wide run gives no fictitious capacity or default 100% |
| CAP-05 | Plateaus, short charge pulses, real reversals and SoC resets follow the versionable profile |
| CAP-06 | Monitoring runs without an open browser; storage and result identity survive a restart |
| CAP-07 | BMS SoH, nominal capacity, measured energy and estimated capacity remain distinguishable |
| CAP-08 | Capacity shows at the top a bank aggregation with sum of estimates, nominal kWh, ratio, number of contributions, status and full date range |
| CAP-09 | A missing estimate gives Incomplete and no complete bank total; a subtotal shown uses the same subset for numerator and denominator |
| CAP-10 | At the bottom of Capacity there is a visible Field legend that explains every capacity field shown |
| CAP-11 | Lifetime is the default; 30 days, 90 days and 1 year filter real historical points without changing the current main estimate |
| CAP-12 | Bank and pack show monitoring start, first comparable estimate, lifetime change, cumulative kWh, EFC, total runs and annual development with explicit coverage |
| CAP-13 | Addition, replacement, removal and profile change segment the bank trend; offline status alone does not change the segment |
| CAP-14 | All run results, daily/monthly totals and configuration history remain available for consultation after restart, archiving and Recorder purge |
| CAP-15 | Optional HA import has dry run, confirmation, provenance, quality check, transactional storage and idempotent overlap handling; unsuitable data yields no fictitious capacity |
| SET-01 | Coverage list shows that all existing settings and relevant diagnostics are present |
| SET-02 | Passive listening is fully read-only, also when a control entity exists |
| SET-03 | Unknown/unavailable tier shows read-only fallback; no disappeared setting |
| SET-04 | A write goes only through existing controls; backend rejects forbidden and invalid commands |
| SET-05 | All inventoried BMS settings and diagnostics are directly on the pack page; no dropdown, accordion or Show advanced needed |
| SET-06 | All settings and diagnostics are in one vertical list on mobile, tablet and desktop; groups are never placed side by side |
| SET-07 | Every settings row shows a readable main name and a visible, more subtle BMS recognition label, linked through the fixed Source key; OVP and OVPR and comparable protection/recovery pairs remain correctly distinguished |
| SET-08 | BMS sublabels are traceable to a verified app/software profile; unknown app text is explicitly marked; both label levels reach at least 4.5:1 contrast and remain readable at 200% zoom |
| OPS-01 | New variant works without extra HACS cards, CDN, Grafana or external database server |
| OPS-02 | Upgrade, resource cache, schema migration and rollback are documented and specifically verified |

For visual delivery, the coding agent supplies real screenshots from Home Assistant: Bank, Overview, Capacity and a pack detail, each in light and dark. At least one mobile screenshot and one screenshot with an offline pack. The clickable design accompanying this specification uses fictitious data and does not replace this integration check.

## 14 Approach for the coding agent

### Build order

1. Read the current repository and its instructions. Check the current entity catalog, dashboard generator, passive listening code and existing tests against the source basis below.
2. Make the pack catalog and the mapping explicit. Arrange stable identity, expected/offline/archived and correct BMS_0 support.
3. Build one shared pack renderer with theme support. Implement Bank, Overview and navigation to visible detail views.
4. Add native history and full settings display; verify read-only fallback and existing write limits.
5. Build durable usage integration and the explicit capacity profile; add Capacity and the detail analysis. Deliver all requested tabs, not just an empty Capacity skeleton.
6. Verify the acceptance criteria, deliver HA screenshots, installation/upgrade instructions and a concise list of remaining limitations.

### Assignment text to pass along

> Implement Battery Bank Compact according to this specification in the existing jkbms2mqtt codebase. Keep the native Home Assistant tab structure with Bank, Overview, Capacity and one visible tab per known pack. Make all dashboard texts English. Show DC current in A and energy in kWh; do not add duplicate DC power fields. Use Charge/Discharge/Balance ON/OFF with the defined source semantics. Use the Battery Pack Card as visual reference, with real HA theme support, red MIN and green MAX and a visible legend at the bottom of every tab. Show the bank aggregation at the top of Capacity and the field legend at the bottom. Build a small locally bundled visualization layer and reuse native HA cards for ordinary history and settings. Observe the dependency budget from section 12. Perform durable usage and capacity calculations in the backend, with explicit provenance and quality status. Keep offline packs and stable physical identity. Implement Lifetime as the default for bank and pack capacity, period filters, cumulative usage fields, annual development, comparable configuration segments and optional controlled HA history import according to sections 5 and 10. Show all BMS settings and diagnostics directly in one vertical column, without dropdown or accordion. Give every setting a readable English main name with a more subtle, verified BMS app/software label below it through the same fixed Source key. Make sure that all headings, text and sublabels explicitly follow the active theme colors and remain readable in dark. Keep existing backend write checks; passive listening remains read-only. Do not create a new charging strategy or BMS limits. Deliver code, necessary migration, documentation, targeted verification and real light/dark screenshots. Name deviations from this specification with reason and practical consequence.

## 15 Source basis and verified references

Examined on 1 December 2026. The design requirements in this document are proposals for the new implementation; source references substantiate the existing possibilities and the chosen inspiration. The coding agent rechecks the checkout that is actually to be extended.

1. **jkbms2mqtt dashboard generator**, commit examined `8514eebe999bf1f0401ecc4541cc27cf65b2bbbb`: [dashboard.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/dashboard.py). Existing card dependencies, entity name derivation, subviews and settings rows.
2. **jkbms2mqtt discovery and passive mode**, same commit: [app.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/app.py), [passive_listener.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/passive_listener.py) and [packs.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/packs.py).
3. **jkbms2mqtt data and settings**, same commit: [entities.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/entities.py), [jk_settings.py](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/src/jkbms2mqtt/protocol/jk_settings.py), [ENTITIES.md](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/docs/ENTITIES.md) and [FIELD_AUDIT.md](https://github.com/basmeerman/jkbms2mqtt/blob/8514eebe999bf1f0401ecc4541cc27cf65b2bbbb/jkbms2mqtt/docs/FIELD_AUDIT.md). Where older documentation and current code differ, the verified code applies.
4. **Sven Hamers Battery Pack Card**, commit examined `70ed2bd8647aad4acc519118b290a2ca5da7b046`: [project](https://github.com/SvenHamers/battery-pack-card), [pack renderer](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/battery-pack-card.js), [stacked renderer](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/battery-stacked-pack-card.js), [MIT license](https://github.com/SvenHamers/battery-pack-card/blob/70ed2bd8647aad4acc519118b290a2ca5da7b046/LICENSE).
5. **Marstek Capacity Monitor**: [how it works](https://github.com/satscan1/marstek-capacity-monitor/blob/main/docs/03-how-it-works.md) and [dashboard gallery](https://github.com/satscan1/marstek-capacity-monitor/blob/main/docs/06-dashboard-gallery.md). Inspiration for capacity comparison, provenance and measurement quality; not proof of compatibility with JK BMS.
6. **Victron VRM Advanced dashboard**: [official manual](https://www.victronenergy.com/media/pg/VRM_Portal_manual/en/advanced-dashboard---analyse-the-data-of-an-installation.html).
7. **Home Assistant views**: [official documentation](https://www.home-assistant.io/dashboards/views/).
8. **Home Assistant actions**: [official documentation](https://www.home-assistant.io/dashboards/actions/).
9. **Home Assistant custom cards and card helpers**: [official developer documentation](https://contributors.home-assistant.io/frontend/custom-ui/card/).
10. **Home Assistant history graph**: [official documentation](https://www.home-assistant.io/dashboards/history-graph/).
11. **Home Assistant theming**: [theme tokens](https://contributors.home-assistant.io/frontend/architecture/theming/) and [frontend integration](https://www.home-assistant.io/integrations/frontend/).
12. **JK BMS app setting names and switches:** [OnVOLT BMS JK Smart Inverter manual](https://onvolt.pl/wp-content/uploads/2025/06/BMS-JK-Inverter-EN-manual.pdf), original app screens on pages 6 (Settings) and 7 (Control); reference profile `jk_pb_app_onvolt_2025_06`. Only the field names and recognition are adopted, not the example values.
13. **JK BMS PC software labels:** [Gobel JK BMS Parameter Specification, 11 March 2025](https://www.gobelpower.com/download/files/JKBMS-Settings-314Ah.pdf), name/meaning table on page 1 and JK-BMS-MONITOR 2.8.0 on page 3.
