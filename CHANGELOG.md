## v3.1.5

> **Meter B release.** No action needed — existing entities, sensor values and
> settings keep their meaning.
>
> AC-coupled systems with a second SAJ meter (e.g. on a third-party solar
> inverter's output) now get its power locally, every 10 s in fast mode. New
> status sensors show whether Meter A and Meter B are connected. Units without a
> second meter are not affected.

### Added

- **Meter B (Second External Meter, e.g. AC-Coupled PV) (#210):** Installations with a second SAJ smart meter on METER_RS485 – typically on the AC output of a third-party solar inverter in an AC-coupled setup – now get a local reading of it. The new sensor "Meter B Power Total" (enabled) sums the three phase powers and updates every 10 s in fast mode, like "CT Grid Power Total"; the per-phase powers "Meter B Real Power 1–3" are available but disabled by default. Devices without a second meter lose nothing: the read is skipped there and no other sensor is affected. Verified on an H2 three-phase unit (H2-15K-T3-AU) against the solar inverter's own AC output (within about 1 %).

- **Meter A and Meter B Status:** New sensors "Meter A Status" and "Meter B Status" (disabled by default) show whether each external meter is connected to the inverter (1 = connected, 0 = not connected). Meter B readings are only published while its status is 1; if the meter goes off wire, they show as unknown instead of keeping the last value.

## v3.1.4

> **Control and connection release.** No action needed — no entity, sensor value
> or setting changes meaning.
>
> Switching charge/discharge schedules or passive mode off now returns the
> inverter to self-consumption instead of a previously remembered mode, and a
> manually set App Mode is no longer overwritten later (#208). The connection is
> more robust: it no longer stays blocked until a restart after a poll timeout,
> reloading the integration no longer leaves Modbus connections open on the
> inverter, and a changed host or port now actually takes effect. Sensors for the
> App Mode, the limits, the schedule bitmasks and slot 1 follow a change at once
> instead of up to a minute later.

### Fixed

- **Inverter Did Not Return to Self-Consumption After Charging/Discharging or Passive Mode (#208):** Switching charge/discharge schedules or passive mode off could put the inverter back into a previous mode instead of self-consumption — the switches appeared to turn the old state back on. Several causes are fixed:
  - An App Mode set by hand is no longer overwritten later by a mode the integration had remembered for restoring.
  - Clearing the last charge/discharge schedule no longer restores passive mode; passive mode is only ended through its own switches.
  - Leaving passive mode no longer forces Time-of-Use mode (1) back on when the schedules were cleared in the meantime.
  - Turning off the Charging/Discharging switch now always clears its schedule bitmask. While the App Mode was not 1, the switch showed off although the schedule was still enabled, and turning it off did nothing — the inverter kept following the schedule.

  If `charge_time_enable` or `discharge_time_enable` is above 0, a schedule is active and the inverter can charge or discharge on it regardless of the App Mode.

- **Connection Could Stay Blocked Until Restart After a Poll Timeout:** After a connection outage, the integration lets a single test request through to check whether the inverter is reachable again. If that request was cut off — by a poll cycle running into its time limit, or by reloading the integration at that moment — the protection never learned the result and kept refusing every Modbus read and write for good: all sensors stayed unavailable and commands failed until Home Assistant was restarted. The same could stop MQTT publishing. A cut-off test request now counts as failed, so the next test runs after the usual wait (30 seconds for Modbus, 60 for MQTT) and the connection recovers by itself.

- **Reloading the Integration Could Leave a Modbus Connection Open:** If a poll or write was still running while the integration was reloaded or unloaded — for example after changing an option — it reconnected the old connection after it had been closed, and nothing closed it again. Every such reload could leave one more connection to the inverter open until Home Assistant was restarted. SAJ inverters accept only a few Modbus TCP connections at once, so other clients (a second Home Assistant, the SAJ app's local access, other tools) could be locked out. A closed connection now stays closed; the new instance uses its own.

- **Changing the Inverter's Address in the Options Had No Effect:** A new host or port entered in the options was only written into the log messages — the Modbus connection itself kept using the address the integration was started with, because pymodbus fixes the target when the client is created and the integration reused that client. After a DHCP change, for example, the integration went on polling the old address until the next Home Assistant restart, while the log claimed it was connected to the new one. A host or port change now reloads the integration, which builds a new connection to the new address; if the inverter is not reachable there, the entry shows "Retrying setup" as on startup. Other option changes (intervals, fast modes, MQTT) still apply without a reload. Found during regression testing of v3.1.3; the defect predates it.

- **Changing the App Mode or a Battery/Grid Limit Was Not Picked Up Right Away:** After setting the App Mode, the export limit, a battery depth or a battery/grid power limit, the matching sensor kept showing the old value until the next full poll (up to 60 s). Worse, the integration's own logic still saw the old App Mode in that window: setting App Mode to 0 and then switching charging on within a minute left the inverter in mode 0 with the charge schedule active, because the integration believed mode 1 was already set and skipped the write. The charging/discharging switches could also show the wrong state meanwhile. These values are now updated immediately after a successful write. Related to issue #208.

- **A Rejected Write Was Retried Nine Times While Polling Waited:** When the inverter refused a write outright — a register this firmware does not support, or a value it does not accept — the integration treated the refusal like a lost connection and repeated it three times with back-off, and the command queue repeated that whole sequence three times again: nine attempts for an answer that was final after the first. Throughout each round all polling was held back, since reads wait for pending writes to finish. Such refusals now end the write after a single attempt with an error in the log, the same way the read path already handles them. *Slave Device Failure*, which can be temporary, and genuine connection errors are still retried as before.

- **Closing the Connection Could Cut Off a Running Request:** When the integration was reloaded or unloaded, and during the periodic connection cleanup, the Modbus connection was closed without waiting for a read or write that was still in progress. That request then failed and had to be repeated, and closing the connection from a background thread could occasionally raise an error in Home Assistant's event loop. The connection is now closed only between requests and from the event loop itself.

- **Charge/Discharge Time Enable Sensors Lagged Behind the Switches:** Turning the Charging or Discharging switch on or off changed the inverter's schedule bitmask, but the `charge_time_enable` / `discharge_time_enable` sensors kept the old value until the next full poll (up to 60 s). They now update immediately.

- **Slot 1 Day Mask and Power Sensors Lagged Behind a Change:** After changing the day mask or power of charge or discharge slot 1, the matching sensors kept the old value until the next full poll (up to 60 s), so automations reacting to them fired late. Slots 2–7 were not affected. Slot 1 now updates immediately like the others.

- **Fast Sensors Could Briefly Show Values From Before a Setting Change:** The 10-second fast poll kept reading while a setting was being written to the inverter, so the fast sensors and their MQTT values could show the state from before the change for one cycle. Like the 1-second loop, it now skips a cycle while a write is in progress.

- **Failed Schedule Writes Left No Trace in the Log:** When the inverter did not accept a change to a time-enable bitmask or to a slot's day mask or power, the integration dropped it without any log entry, so the input showed the new value while nothing pointed to the failure. Both cases now log a warning with the value and register. The input still shows the value it was set to until it is set again; the matching sensor shows what the inverter actually holds.

### Code Quality

- **Internal MQTT Client Uses the Current paho-mqtt Callback API:** With a custom MQTT broker configured, the built-in paho-mqtt client was created with the deprecated version 1 callback API, which logs a deprecation warning on paho-mqtt 2.x and will stop working once that API is removed. It now uses version 2. Connection, authentication-failure and disconnect messages work as before; paho-mqtt 1.x is still supported.

- **Unload Always Reaches the Connection Close:** Two teardown steps were not guarded, so an error in the first one would have skipped closing the Modbus connection. Every step is now guarded and the connection is always closed. No change in normal operation.

- **Empty Slot Update No Longer Writes a Default Power:** A slot day-mask/power update that carried no value at all still went through the read-modify-write and, on a cleared slot register, wrote the default power of 10 %. It is now skipped. Only reachable through a malformed internal call; the inputs always pass a value.

- **Time Inputs Report an Invalid Time as an Error:** The time entities checked the `HH:MM` format themselves and, on a mismatch, only wrote a log line and returned, so a caller would have seen success. Home Assistant already rejects such values before they reach the entity, so this check never fired in practice. It now raises a translated validation error instead of failing silently, consistent with the number inputs. No change in behaviour.

- **Removed the Unused Host-Change Method:** `ModbusConnectionManager.update_config` could not move the connection to a new address, because pymodbus fixes the target when the client is created. Since a host or port change now reloads the integration, the method was only ever called with the current address and returned at once. It is removed so it cannot be reused for a host change by mistake. No change in behaviour.

- **Removed Unused Code:** Two unused constants (`FAST_POLL_DEFAULT`, `STARTUP_DELAY_MQTT`), an unused lock-order key, a never-read attribute (`_fast_unsub`) and a redundant exception clause are gone. No change in behaviour.

## v3.1.3

> **Inputs and setup release.** ⚠️ **One change needs action:** the eight sensors
> that mirror power settings — the four passive charge/discharge powers and the
> battery/grid power limits — now show the raw register value instead of a
> percentage, ten times the previous number (50 % → 500). Automations, templates
> and dashboards comparing against them need new thresholds; the same applies to
> their MQTT values.
>
> Everything else is fixes. Many input fields did not show what the inverter
> actually holds: thirteen displayed a built-in default or a tenth of the register
> value, and slot 1 of the charge/discharge schedule reverted to its defaults after
> every restart — so saving a displayed value back could write something nobody
> intended. Setup now tests the connection, rejects a name already in use and no
> longer orphans switches, numbers and texts when the entry is renamed; a failed
> start no longer leaks timers on every retry. Fast sensors are created disabled on
> new installations, as they wrote about 10,000 database rows a day even with fast
> polling off. Rejected inputs now fail visibly instead of reporting success, and
> the MQTT password is masked.

### Changed

- **⚠️ Power Setting Sensors Show the Raw Register Value:** Eight sensors that mirror writable power settings now show exactly the number stored in the register, without a unit — the same number their input writes. Affected: `sensor.saj_passive_grid_charge_power`, `sensor.saj_passive_grid_discharge_power`, `sensor.saj_passive_battery_charge_power`, `sensor.saj_passive_battery_discharge_power`, `sensor.saj_battery_charge_power_limit`, `sensor.saj_battery_discharge_power_limit`, `sensor.saj_grid_charge_power_limit` and `sensor.saj_grid_discharge_power_limit`. Previously they were divided by ten and labelled `%` (50 % for a register holding 500), while the matching input showed and wrote 500, so sensor and input disagreed by a factor of ten. **Their values are now ten times higher than before** (50 → 500, where 1100 = 110 % of rated power); automations, templates and dashboards that compare against these sensors need their thresholds multiplied by ten. The same applies to the values published over MQTT. The four power limits also lose the *battery* device class, which describes a state of charge and did not fit a power limit, and all eight no longer keep long-term statistics — they are settings that rarely change, and their history is still recorded. Home Assistant raises a one-time repair notice for the removed statistics, which can be confirmed under *Developer Tools → Statistics*. The three battery depth sensors (on-grid/off-grid discharge depth, charge depth) are unchanged: their raw value already is the percentage.

### Fixed

- **Fast Sensors Filled the Recorder Database:** The 21 *Fast* sensor variants were meant to stay out of the database and had their `state_class` removed for that purpose. That only keeps them out of the long-term statistics — the recorder still writes every state change of every entity. On the development instance they produced about 9,700 rows a day with fast polling switched **off** (they then just mirror the regular sensors on the main interval), and with fast polling on it is roughly six times as many per sensor. Fast sensors are now created disabled on new installations; enable the ones you need when you turn on *Realtime sensors (10s)*, whose description in the options now says so. **Existing installations are unchanged** — to stop the recording, either disable the Fast sensors you do not use or add `recorder: exclude: entity_globs: [sensor.saj_fast_*]`. The wiki also listed the regular sensors (`sensor.saj_pv_power` …) as the ones that update every 10 seconds, which invited excluding exactly the wrong entities from the recorder — and with them their statistics and energy dashboard data; it now names the Fast sensors and shows the exclude.

- **Input Numbers Did Not Show the Value in the Register:** Number inputs write the raw register value — `500` in *Passive Grid Charge Power* is 50 % — but on startup most of them did not display it. The four passive power inputs showed the scaled sensor value instead (`50` where the register holds `500`), so re-entering the displayed number wrote a tenth of the intended power. Nine others — *App Mode*, *Export Limit*, the three battery depth/limit percentages and the four battery/grid power limits — looked for the value under a key the reader never uses and always showed their built-in default (e.g. *Battery On Grid Discharge Depth* stuck at 20) regardless of what the inverter was set to. All 18 now start with the raw value of the register they write; verified for every one of them against the real readers.

- **Charge/Discharge Slot 1 Inputs Always Showed Their Defaults:** The readers store the first slot without a number (`charge_start_time`, `charge_day_mask`, …) and slots 2–7 with one (`charge2_start_time`, …), while the inputs looked up `charge1_…` for slot 1. Its start and end time, day mask and power percent — for charging and discharging — therefore showed 01:00/01:10, 127 and 5 % after every restart, whatever the inverter had stored. They now show the stored values, like slots 2–7 already did.

- **Number Entities Were Polled for Nothing:** The 46 number entities left Home Assistant's entity polling switched on without implementing an update, so every 30 seconds Home Assistant rewrote all of them with their unchanged values. They now opt out of polling like the text entities already did; their values are written on setup and on every change, as before.

- **Failed Setup Attempts Leaked Background Resources:** When the inverter was unreachable while Home Assistant started, the first poll failed and Home Assistant retried the setup with backoff — but each attempt left behind what the hub had already started: the five-minute cache cleanup timer, the MQTT component-load listener and, with an external broker configured, the Paho client. Every retry added another set, all running until the next restart. The hub is now torn down before the failure is passed on to Home Assistant, so a retry starts from a clean slate.

- **Permanent Setup Errors Were Retried Forever:** Setup turned every exception into "not ready yet", so a fault that can never resolve on its own — an unusable stored option, a bug in the hub's construction — made Home Assistant retry indefinitely, showing the entry as "Retrying setup" with only a one-line message in the log. Such errors now fail the setup with the full traceback, which is what a bug report needs. An unreachable inverter is unaffected and is still retried as before; that case was already reported as "not ready" by the first poll itself.

- **Failed Unload Left Entities Running Against a Stopped Hub:** If Home Assistant could not unload one of the entity platforms, the integration still shut down its connection, timers and MQTT publishing. The entities that stayed behind then showed frozen values and accepted writes that went nowhere until the next restart. The hub now stays up when the unload fails, matching what Home Assistant does with the entry itself. A normal unload or reload is unaffected.

- **Renaming the Integration Entry Orphaned the Controls:** Switch, number and text entities took their unique ID from the entry's title, sensors from the name entered at setup. Renaming the entry under Settings → Devices & Services changes only the title, so after the next restart Home Assistant created every switch, number and text entity again with a `_2` suffix and left the originals behind as unavailable — breaking automations, scripts and dashboards that used them. All platforms now use the setup name, which never changes. For entries that were never renamed nothing changes. **If you have already renamed your entry**, your controls currently carry the title-based IDs; after this update they return to the original ones from before the rename. Entities created after the rename then show as unavailable and can be deleted, and automations created since then need their entity IDs checked.

- **A Second Inverter With the Same Name Lost Its Entities:** Setup only checked that the host was not configured yet. Entity IDs are derived from the name, though, so a second inverter added under the name of an existing one — easy to do, since every entry defaults to "SAJ" — produced the same unique IDs, and Home Assistant silently dropped the second inverter's entities as duplicates. The setup form now rejects a name that is already in use. Existing entries and their entity IDs are unchanged.

- **Setup Accepted an Inverter It Could Not Reach:** The setup form only checked that the host looked like a valid address. A typo in the IP or the wrong port still created the entry, which then sat in "Retrying setup" with nothing in the form to say why. Setup now opens a test connection first and shows "Failed to connect" right in the form if that fails, so the input can be corrected on the spot. Changing the host in the options also checks it is a valid address now; no test connection is made there, so options can still be saved while the inverter is offline.

- **Unlabelled Fields in the Options Form:** Host, port, scan interval and the MQTT broker host, port, username and password had no translation, so the options form showed their internal keys (`mqtt_user`, `scan_interval`, …) instead of readable labels. All seven now have labels in English, German, Spanish, Dutch and Portuguese.

- **Power Inputs Only Allowed 10 % Steps:** *Export Limit*, the four passive powers and the four battery/grid power limits moved in steps of 100 — 10 % of rated power, 800 W on an 8 kW inverter — although the registers resolve to 0.1 %. A value the inverter already held, such as 190, did not fit that grid, and the UI could flag it as invalid. They now move in steps of 10 (1 %).

- **Battery Limit Inputs Accepted Values the Inverter Does Not Allow:** *Battery On Grid Discharge Depth* and *Battery Off Grid Discharge Depth* accepted 0–4 %, *Battery Capacity Charge Upper Limit* (the SOC the battery is charged up to) accepted 0–19 %, although the protocol only allows 5–100 % and 20–100 % for these registers (`0x3644`–`0x3646`). The inputs now start at the protocol minimum, so Home Assistant rejects such values before anything is written.

- **Rejected Inputs Reported Success:** Two cases discarded a command while the action still reported success. *App Mode* accepts 0–12 but only 0, 1, 2, 3, 10 and 12 are valid; any other value in that range was dropped with a line in the log, while the UI and automations carried on as if it had been written. The charge/discharge and passive switches ignore a second toggle within two seconds, again only with a log warning, so an automation switching quickly lost the second command without noticing. Both now fail the action with a clear, translated message — e.g. "5 is not a valid value for App Mode. Allowed: 0, 1, 2, 3, 10, 12." — which the UI shows and which stops the automation. Number inputs also update their displayed value only after the write was accepted, so a failed write no longer leaves a value on screen that was never sent.

- **MQTT Password Shown in Plain Text:** The MQTT password in the options form was an ordinary text field, so anyone looking at the screen while the options were open could read it. It is now a password field with masked input. The stored value is unchanged.

- **Untranslated Error Messages:** Entering an invalid host during setup, or a scan interval below 60 seconds in the options, showed the raw error key (`invalid_host`, `invalid_scan_interval`) instead of a message. Both now show a readable error in all five languages.

- **Changing the Host Kept the Old Address Reserved:** A config entry is identified by the host it was set up with, and changing the host in the options did not update that identity. Adding an inverter at the old address later was then refused as "already configured", although nothing used it any more. The entry now follows its current host. The options form also rejects a host that another entry is already using, which it previously accepted — leaving two entries polling the same inverter.

### Code Quality

- **Coordinator Receives Its Config Entry Explicitly:** The hub's `DataUpdateCoordinator` found its config entry through Home Assistant's setup context instead of being handed it. That works as long as the hub is created inside `async_setup_entry`, which it is, and Home Assistant does not enforce the explicit form for custom integrations — but the documented pattern passes `config_entry=` directly, which no longer depends on where the hub is constructed. No behaviour change.

## v3.1.2

> **Reliability release:** Six defects, five of which only surfaced once something
> went wrong. A reload during a schedule write could leave the inverter holding a
> half-applied charge slot. Registers a device does not implement were decoded as
> measurements, writing nonsense into long-term statistics for months. The circuit
> breaker never opened while the device was unreachable, so every cycle kept retrying
> a dead host — and once it did open, its own rejection forced the reconnect it exists
> to suppress. `pv1Power`/`pv2Power` were missing from MQTT entirely in ultra-fast
> mode. New on top: a fast grid-meter reading for newer H1 firmware that no longer
> fills the legacy CT register, and inverter-side battery values that stay available
> when the BMS block does not.

### Added

- **Fast Grid-Meter Reading via Meter A (issue #196):** Newer SAJ H1 firmware (seen on an H1-6K-S2-15, display 3.03 / controller 1.377) leaves the legacy CT register `0x40A1` at 0 while still serving the Meter A registers, which left `sensor.saj_fast_ct_grid_power_watt` and the `CT_GridPowerWatt` MQTT topic stuck at zero. The Meter A block was already being read — `Meter_A_PowerW`, `Meter_A_PowerW_2` and `Meter_A_PowerW_3` are `0xA03F`, `0xA045` and `0xA04B`, and `CT_GridPower_total` already summed them — but only on the 60s cycle. `read_meter_a_data` now also runs in the 10s fast loop and `CT_GridPower_total` joined `FAST_POLL_SENSORS`, which gives it a fast sensor entity and an MQTT topic. The existing `CT_GridPowerWatt` is deliberately left alone rather than being overridden from `0xA03F`: that register is phase 1 only, so it would be wrong on three-phase installations, and the legacy register still works on firmware that populates it. Not added to the 1s ultra-fast loop, which stays on a single register block by design — `CT_GridPower_total` therefore updates at 10s in fast mode and at 60s in ultra-fast mode, the same trade-off that already applies to `pv1Power`/`pv2Power`. A device that rejects the Meter A block drops it from the fast poll after the first rejection (retried once a day) and keeps every other fast sensor working.

- **Inverter-Side Battery Voltage, Current and Power (`0x4067`–`0x406D`):** Seven registers sat in a gap between two blocks the integration already read — `offgrid_output` ends at `0x4066`, `additional_data_1_part_1` began at `0x406E` — so `BatVolt`, `BatCurr` and `BatPower` were never fetched although both the H2 and the HS3 protocol documents list them. These are measured by the inverter itself rather than reported by the BMS, which matters because battery voltage, current and power previously came only from the `0xA000` BMS block: when that block is silent (battery in standby, BMS protocol fault) or absent (an HS3 does not implement it at all, leaving the sensors at a constant 0), there was no second source even though the inverter kept measuring. `additional_data_1_part_1` now starts at `0x4067` with a count of 22 and the decode map gained seven leading entries, so this costs no extra Modbus read. Every pre-existing key still decodes from the same address as before. New entities: *Battery Voltage (Inverter)*, *Battery Current (Inverter)* and *Battery Power (Inverter)* are enabled by default and named to distinguish them from the BMS-sourced `Battery 1 Voltage`/`Battery 1 Current` and from `Battery Power`, which is the aggregate `TotalBatteryPower` at `0x40A6`. *BUS Voltage Master*/*Slave* (DC link, diagnostic) and *Battery Controller 1/2 Current* are disabled by default; the latter two are documented for H2/HS2 only. Widening the block rather than adding a separate one carried one risk worth naming: a device that answered a block containing `0x406B`/`0x406C` with `IllegalDataAddress` instead of zeros would have had the whole block dropped, taking the four PV strings, `BatTemp` and `batEnergyPercent` with it. That is now ruled out by measurement on both model lines, with matching scaling factors. On an H2 the values cross-check against the BMS block: 207.6 V against `Bat1Voltage` at 206.6 V, with current and power consistent. On an HS3 (firmware `1.15.1.168.1.168`, measured by @fvezzoli in #202) the 22-register read succeeds, `0x406B`/`0x406C` return zeros rather than an exception, and the values decode as 464.7 V / −1.27 A / −599 W — internally consistent to within 1.5 %. No fallback to a separate block is needed.

### Fixed

- **Half-Written Charge/Discharge Slots on Reload:** `ChargeSettingHandler.shutdown()` cancelled its command worker outright, without waiting for the command it was executing. One command can write several registers in sequence — a schedule slot is three (start, end, day mask + power) — so a cancellation between them left the inverter holding a partially applied slot: new start and end times paired with the old day mask, or vice versa. Nothing ever corrected it, because after the reload the integration read that mixed state back as the current one, and the device meanwhile charged or discharged on a schedule the user never set. The window opened on every integration reload, options change, HACS update and Home Assistant shutdown that happened to coincide with a slot write. `shutdown()` now discards commands that have not started yet and gives the in-flight one up to 10s to finish before falling back to cancelling it (the connection is still open at that point; the hub closes it only afterwards). The bound is deliberate rather than open-ended: against an unresponsive device a single command can retry for minutes, far longer than Home Assistant waits for an unload, so the wait covers the healthy case — where the writes take milliseconds — and logs a warning naming the affected slot when it does not.

- **`0xFFFF` Was Decoded as a Measurement Instead of "Not Available":** Unsigned registers that a device does not implement come back as `0xFFFF`, and the decoder treated that as a reading. On PV strings this produced `6553.5 V`, `655.35 A` and `65535 W` for inputs that are not physically connected. The damage was not limited to the display: these values went into Home Assistant's long-term statistics every hour, where they survive a fix and distort any graph or energy dashboard the sensor appears in. On the H2 used for development, `sensor.saj_pv3_voltage` and `sensor.saj_pv4_voltage` had been recording 6553.5 V hourly since February 2025 — 8501 entries before this was noticed — because that unit answers `0xFFFF` on the voltage registers of its two unused MPPT inputs. It is firmware-dependent rather than model-specific: an HS3-10K reports `0xFFFF` across all six PV3/PV4 registers (@hcaltenco, #202), an HS3-6K reports 0 at the same addresses (@fvezzoli, #202), and the H2 sits in between. `_read_modbus_data` now omits the key entirely when an unsigned 16-bit register reads `0xFFFF`, so the entity reports `unknown` instead of a number. That is the honest state for "the device does not supply this value"; note it is `unknown` and not `unavailable`, because availability follows the coordinator's last update, not the presence of an individual key — templates and automations that test for `unavailable` need to check `unknown` as well. The suppression is deliberately restricted to unsigned values: on `16i` the same bit pattern is a legitimate −1, and real registers rely on it (`directionBattery` signals discharging that way), while on `32u` the equivalent sentinel would be `0xFFFFFFFF` and an energy counter may legitimately approach it. Suppressions are logged behind the existing opt-in flag (`SAJ_DEBUG_MODBUS_READ=1`) rather than at plain DEBUG: the condition is static on a given device, so an ungated log repeats every poll cycle forever — four lines a minute on a unit with two unused MPPT inputs, enough to bury everything else. With the flag set, the log names the absolute register address and the key, so a false positive stays diagnosable. **Existing statistics are not cleaned up by this release** — values already recorded remain until they are removed under Developer Tools → Statistics.

- **Circuit Breaker Never Opened While the Device Was Unreachable:** `_should_trip_circuit_breaker` counted `ConnectionException`, `ConnectionError` and `OSError`, but the error that actually reaches the breaker during a full outage is `ReconnectionNeededError`: once the device stops answering, `_on_modbus_retry` tries to reconnect, that fails too, and it raises `ReconnectionNeededError` out of the retry loop in place of the original exception. Since that type was not in the list, the failure counter never moved and the breaker stayed CLOSED for the entire outage — so every poll cycle ran the full sequence of 3 read attempts plus 3 connect attempts against a host that was not there, indefinitely. Added it to the predicate. The breaker now opens after the configured three failures and the reconnect attempts stop until its timeout elapses; recovery is unchanged, the HALF_OPEN probe closes it again as soon as the device answers. Found while verifying the rejection fix above, which only covered the case where reconnecting still succeeded.

- **Circuit Breaker Rejections Triggered the Reconnects They Exist to Prevent:** The breaker signalled a declined call by raising a bare `ConnectionError`, which `_try_modbus_operation` could not tell apart from a genuinely lost socket — it converted every one of them into `ReconnectionNeededError`. The hub answers that by calling `notify_error()` and `reconnect()`, so a rejection whose entire purpose is "stop contacting this device" forced a socket teardown plus a connect attempt of up to 10s, once per poll cycle, and aborted the remaining reader groups with it. Rejections now use a dedicated `CircuitBreakerOpenError`; it still derives from `ConnectionError`, so existing handlers keep treating it as "no data this cycle", but the retry path passes it through untouched and the hub ends the cycle without reconnecting. The fast/ultra-fast loops log it at debug instead of emitting a warning per tick for the length of the outage.

- **Part-1 Fast Sensors Were Missing From MQTT in Ultra-Fast Mode:** The slow loop skipped every key in `FAST_POLL_SENSORS` when publishing to MQTT, on the assumption that a fast loop was covering them. The 1s ultra-fast loop only reads `part_2`, though, so the `part_1` keys — `pv1Power` and `pv2Power` — were excluded from the slow publish while nothing else ever published them: in ultra-fast mode they were absent from MQTT entirely, even though the matching Home Assistant entities still updated every 60s. The slow loop now skips only the keys the fast loop actually published on its last cycle. That set starts empty and is cleared when the loops stop, so whenever no fast loop is live the slow loop covers everything.

- **Command Worker Spun for the Lifetime of the Integration:** `_process_queue()` only left its loop when shutdown had been requested *and* the queue was empty. With an idle queue the 0.5s `wait_for` timeout simply looped back, so after the first setting was ever written each config entry kept a task waking twice a second for as long as Home Assistant ran, with `_is_processing` stuck at True. Workers now stand down once the queue drains and are started again by the next command. The retirement clears `_is_processing` under the same lock `_ensure_worker()` checks it under, so a command arriving in that window either finds a live worker or starts a fresh one — it can never find neither and be stranded. The task's done-callback also no longer resets the worker handle unconditionally, which would otherwise discard a successor's handle now that workers come and go.

### Code Quality

- **Removed Unreachable Eviction Logic From the RMW Lock Registry:** `hub.py` guarded its per-register read-modify-write locks against unbounded growth with an `OrderedDict`, `move_to_end` bookkeeping, a parallel last-access dict, a one-hour TTL sweep on the five-minute cleanup timer, and a hard cap of 64 enforced in two separate places. The set of addresses that can ever reach it is fixed at import time, though: `RMW_REGISTER_ADDRESSES` is derived from the seven charge and seven discharge slots, so the dict tops out at 14 entries and the cap was never reachable. Replaced with a plain dict and `setdefault`, removing roughly 45 lines. Had the eviction ever run it would also have been wrong — it could drop a lock while it was held, letting the next caller create a second lock for the same register and lose the serialisation the mechanism exists to provide.

- **Centralized the MQTT Config Keys:** `mqtt_host`, `mqtt_port`, `mqtt_user` and `mqtt_password` existed as constants in `config_flow.py` but were spelled out as bare strings everywhere else — in `const.py`'s `DEFAULT_CONFIG_SCHEMA` and in the config lookups in `hub.py` and `__init__.py`, twelve literals in total. `const.py` could not import them, since `config_flow.py` already imports from `const.py`, so the constants moved the other way: they are now defined in `const.py` alongside the other `CONF_*` keys and imported by the three modules that use them. A typo becomes an import error instead of a `KeyError` at runtime. The key strings and defaults are byte-for-byte unchanged, so existing config entries load without migration.

- **Removed Two Unused Legacy Methods:** `ChargeSettingHandler.has_pending()` and `get_optimistic_overlay()` had no callers anywhere in the integration. `get_optimistic_overlay()` unconditionally returned `None` and documented why it was not needed; `has_pending()` read `_is_processing`, which was stuck at True for the lifetime of the integration before the worker fix above, so it would have answered "yes" even with an empty queue.

## v3.1.1

> **Maintenance release:** No change to Modbus behaviour or to any sensor value. Most of
> the work removes duplicated scaffolding — in the Modbus retry path, across the four
> entity platforms, and in the options flow, which now reads its defaults from the same
> table the hub already uses instead of repeating them as literals that could drift apart.
> The user-visible parts are small: a Spanish translation, Portuguese error messages that
> were never actually displayed, and help text explaining that Ultra Fast (1s) publishes
> over MQTT only and switches the 10s loop off — behaviour that is easy to mistake for
> PV1/PV2 having stopped working.

### Added

- **Spanish Translation:** Added `es.json`, covering the config step, the error and abort messages, the options labels and the new help texts described under Documentation.

### Fixed

- **Portuguese Error Messages Were Never Displayed:** `pt.json` carried its `error` and `abort` blocks as siblings of `config` rather than inside it. Home Assistant resolves those under `config.error` / `config.abort`, so the Portuguese "already configured" and "invalid scan interval" messages silently fell back to untranslated text. Moved both blocks into `config` and added the missing minimum-interval hint to the Portuguese `scan_interval` label. All five language files now expose an identical set of key paths.
- **Stopped Polling Text Entities That Never Fetch New Data:** `SajTimeTextEntity.async_update()` was an empty `pass` with a comment saying it exists "to avoid additional Modbus requests" — but `_attr_should_poll` was never set to `False`, so Home Assistant kept calling that empty method on a timer for all 14 time entities anyway. Set `_attr_should_poll = False` and removed the now-redundant `async_update()`; values still come from `async_added_to_hass()` and `async_set_value()` as before.

### Documentation

- **Documented the Realtime (10s) vs. Ultra Fast (1s) Trade-off:** The two polling options are not cumulative — enabling Ultra Fast switches the 10s loop off, so Home Assistant entities drop back to the main scan interval and `pv1Power`/`pv2Power` stop being polled entirely (they sit in the register block the 1s cycle deliberately skips to stay short). The 1s resolution only ever existed on MQTT. This was intended behaviour but invisible in the options dialog, where enabling Ultra Fast looks like a strict upgrade while it actually makes the HA entities slower. Added `data_description` help text for both options in every translation (en/de/es/nl/pt) and a comparison table to the README. No behaviour change.

### Code Quality

- **Consolidated Read/Write Retry Scaffolding:** `try_read_registers` and `try_write_registers` in `modbus_utils.py` were structurally identical past the actual register operation — host/port validation, retry handler setup, circuit-breaker call, and reconnect-on-failure conversion to `ReconnectionNeededError` were duplicated once per function. Extracted into a shared `_try_modbus_operation` helper; the per-operation `read_once`/`write_once` closures and all retry counts, delays, and exception handling stay exactly as before. As a byproduct, this also removed a duplicate debug log line: `_retry_with_backoff` already logs each failed attempt, and thin `on_read_retry`/`on_write_retry` wrappers were logging the same event a second time in different words.
- **Merged Triplicated Entity Setup Loop:** `number.py`'s `async_setup_entry` built `SajGenericNumberEntity` in three separate loops (static definitions, charge slots, discharge slots) with identical kwargs, differing only in the source list. Concatenated the three definition lists and replaced the loops with a single list comprehension; entity order, count (46), and all constructor arguments are unchanged.
- **Merged Duplicated Entity Setup Loop in text.py:** Same pattern as the `number.py` fix above — `async_setup_entry` built `SajTimeTextEntity` in two identical loops (charge slots, discharge slots). Concatenated the definition lists into one list comprehension; entity order (charge before discharge) and count (28) are unchanged.
- **Simplified Default-Time Lookup:** `SajTimeTextEntity.__init__` derived one of four default time strings via nested if/elif/else on the entity name. Replaced with a `_DEFAULT_TIMES` dict lookup; all four default values (charge 01:00/01:10, discharge 02:00/02:10) are unchanged.
- **Extracted Shared Fast-Listener Unregister Helper:** `sensor.py` removed the fast-update listener in two places — the config-changed branch of `_update_fast_listener_registration()` and `_cleanup_fast_listener()` — with the same try/except/finally block duplicated in both. Extracted into `_unregister_fast_listener()`; the `_is_active` teardown handling stays in `_cleanup_fast_listener()`, which was the only real difference between the two sites.
- **Extracted Version-Join Helper:** `_update_device_info_from_inverter_data()` in `__init__.py` built `sw_version` and `hw_version` with the same four-line pattern (collect parts, dot-join while skipping `None`, write to `device_info` if non-empty). Replaced with a `_join_version(data, *keys)` helper; output format is unchanged.
- **Options Flow Reads Defaults From One Table:** `config_flow.py` spelled out every config default as a literal (`1883`, `"saj"`, `""`, `False`) in both `async_step_init()` and `_get_options_schema()`, while `const.py` already defines `DEFAULT_CONFIG_SCHEMA` — the table `__init__.py` reads via `get_config_values()`. The values agreed, but nothing enforced it: changing `DEFAULT_MQTT_PORT` would have updated the hub and silently left the options form behind. Both methods now read through one `_current()` accessor backed by that table, which also collapses the twelve-line `setdefault()` backfill in `async_step_init()` into a single dict merge. Behaviour is unchanged, including the deliberate asymmetry where a sub-minimum scan interval is clamped when prefilling the form but rejected when submitted; the topic-prefix fallback keeps its own strip-and-default handling, which a plain lookup cannot express.
- **Shared Base Class for Entity Init:** `sensor.py`, `switch.py`, `number.py` and `text.py` each set `self._hub = hub` and `self._attr_device_info = device_info` identically in their constructors. Extracted into `entity.py`'s `SajBaseEntity`, called explicitly from each constructor rather than through `super()`, so it doesn't interact with `CoordinatorEntity`'s own `__init__` in `sensor.py`/`switch.py` or require `number.py`/`text.py` to become coordinator entities (see the F4 decision to keep those as plain input fields).
- **Merged Stacked Section Headers:** `modbus_utils.py` had two `# ====` section headers (`CONNECTION MANAGEMENT` / `CONNECTION POOLING OPTIMIZATION`) back-to-back with no content between them, a leftover from an earlier refactor. Merged into one heading.

## v3.1.0

> **Stability release:** Closes three separate paths that could silently stop polling —
> the integration would go completely quiet, with no log output, until it was manually
> reloaded (issue #197). Also fixes a race in the settings write queue, makes ultra-fast
> MQTT actually deliver its 1-second resolution, and makes degraded devices visible in
> the log instead of silently dropping whole groups of sensors.


### Fixed

#### Polling stability

- **Ultra-Fast Alone Now Survives a Restart:** Enabling only Ultra-Fast, without also enabling Fast, is the sensible setup for anyone consuming the live data over MQTT — Ultra-Fast publishes to MQTT and deliberately does not update the 10-second Fast entities. But at startup the integration only checked the Fast option, so the 1-second loop never started and no MQTT data arrived until the options were saved again. It then worked until the next restart, when it silently stopped again. Both options are now checked at startup, matching what saving the options already did.
- **Polling No Longer Stops Silently (#197):** If a Modbus operation stalled — most commonly a connect against an unresponsive communication module, which pymodbus performs without any timeout of its own — the poll cycle never returned. Home Assistant's coordinator does not impose a timeout on an integration's update method, so it waited on that cycle forever: no further refresh was ever scheduled and nothing at all was logged. Polling stayed dead until the integration was manually reloaded, in one report for over 10 hours. Connect attempts are now capped at 10 seconds and the whole poll cycle is bounded, so a stalled cycle fails visibly and the next one runs as normal.
- **A Single Bad Poll No Longer Blanks Every Sensor (#197):** The integration replaced its entire data cache with each poll cycle's result. If one cycle came back with little or nothing — likely when several register blocks are unsupported and already excluded — every other sensor lost its value and showed as `unknown`, while the update still counted as successful so the entities stayed "available". Cycle results are now merged into the cache, so a degraded cycle leaves previously known values intact. Values belonging to a register block that gets permanently disabled are dropped explicitly, so nothing keeps displaying a frozen reading.
- **Changing the Scan Interval Can No Longer Stop Polling (#197):** When the scan interval was changed in the options, the integration cancelled the coordinator's refresh timer and then scheduled a new one. If that second step failed, polling was left with no timer at all — the integration went quiet until it was reloaded, and the only trace was a debug message invisible at normal log levels. The manual cancellation is gone (Home Assistant's scheduler already replaces the timer itself), so the window no longer exists, and any failure is now logged as an error.

#### Settings writes

- **Enabling a Slot No Longer Discards Your Operating Mode:** Activating a charge or discharge slot switches the inverter to App Mode 1 (Time of Use), which is intended — slots only take effect in that mode. But clearing the last slot again always dropped the inverter to App Mode 0 (Self Consumption), whatever mode had been selected before. Anyone running e.g. Peak Shaving who briefly enabled a slot was silently moved to Self Consumption and had to notice and set the mode back by hand. The previously selected mode is now remembered when slots take over and restored when the last one is cleared; Self Consumption remains the fallback when there is nothing to restore. Passive Mode keeps its own precedence and its existing restore path.
- **No More Concurrent Command Queue Workers:** Settings writes are serialized through a single command queue worker, but `process_pending()` — called on every 60-second poll — checked the "worker already running" flag without holding the queue lock. If that check happened to interleave with a write triggered from an entity, a second worker could start and drain the same queue in parallel. Two workers issuing read-modify-write sequences at the same time could clobber each other on the shared charge/discharge registers (`0x3604`/`0x3605`), so a slot enable/disable could silently get lost. Worker startup now happens in one place under the queue lock, and the worker task is always tracked so it is reliably cancelled on unload.
- **Settings Writes No Longer Wait Behind a Full Poll Cycle:** The 60-second poll now waits for any in-flight register write to finish before it starts reading, which the 1-second ultra-fast loop and the read-modify-write path already did. Previously a poll could start mid-write and refresh the cached inverter data with pre-write values, so a following read-modify-write operation read a stale value as "current" — and writes triggered from the UI could be delayed by the length of a poll cycle.
- **App Mode 10 (Peak Shaving) Allowed Again:** `number.saj_app_mode` had its allowed values locked down in v2.8.6 to `[0, 1, 2, 3, 12]` to block undefined intermediate values, but this accidentally also blocked the valid and documented mode `10` (Peak Shaving Mode). It is now back in the whitelist.

#### MQTT

- **Ultra-Fast Mode Now Actually Publishes Every Second:** MQTT publishing throttled repeat values of the same key to one every 2 seconds — but ultra-fast polling reads every 1 second, so every second update was silently discarded and topics only refreshed every 2-3 seconds. The rate limit now follows the poll mode (0.5 s with ultra-fast enabled, 2 s otherwise), so ultra-fast delivers the resolution it promises. Behaviour in the 10-second and 60-second modes is unchanged.
- **MQTT Topics No Longer Vanish After Restart:** Sensor values are now published with the MQTT `retain` flag set, so the broker keeps the last known value for each topic. Previously, if no publisher (Realtime/Ultra-Fast polling or "Publish all sensors") ran again after a Home Assistant restart, the whole `saj` topic tree stayed empty until a value was published again.

#### Entities

- **Number and Time Inputs Now Initialize from Live Inverter Data:** After a Home Assistant restart, writable Number and Text entities for charge/discharge settings used to show hard-coded default values until the next 60-second poll refreshed them. They now read their current value from the hub cache as soon as the entity is added, so the UI reflects the inverter's actual state immediately.
- **Device Info Shows Firmware and Hardware Versions:** The SAJ device page now displays the inverter's software and hardware versions (read from the static inverter data after the first successful refresh) and a model hint.
- **Reduced Database Writes for Power Sensors:** Power and apparent-power sensors no longer use `force_update=True`, so Home Assistant only records a state change when the value actually changes instead of writing every 10-second fast-poll tick to the database.
- **Defensive Circuit Breaker Context Reset:** The ContextVar that routes each Modbus call to the correct per-instance circuit breaker is now reset defensively. If a task is cancelled during cleanup, the reset no longer raises an unhandled exception.

### Changed

- **Switch Names No Longer Repeat the Device Name:** The four control switches built their name as `"<device> <label>"` while Home Assistant prefixed the device name again, so the UI showed entries like *SAJ H2 SAJ H2 Charging Control*. They now use `has_entity_name`, matching how the sensors already worked, and display as *Charging Control*, *Discharging Control*, *Passive Charge Control* and *Passive Discharge Control* under the device. **Only the displayed names change** — `unique_id` and `entity_id` are untouched, so existing automations, scripts and dashboards keep working. Anything that referenced a switch by its friendly name will need updating.
- **Disabled Register Blocks Are Now Reported Regularly (#197):** When a register block turns out to be unsupported by the inverter's firmware, it is excluded from polling and logged once. After that there was no trace of it at all, so a partially degraded device looked completely healthy in the log while entire groups of sensors silently stopped updating. The integration now logs a summary of all currently excluded blocks once an hour.

### Code Quality

- **Single Owner for the Pending-Write Flag:** Flipping a charging, discharging or passive switch set the `_pending_<x>_state` attribute in the hub and then again in the settings handler, with the same value, and additionally spawned a task to start the queue worker that `queue_command()` already starts on its own since the queue fix in this release. Both duplicates are gone; the handler is now the single writer of the flag and runs before the state push, so the switch's `pending_write` attribute is set the moment Home Assistant reads it.
- **One Source of Truth for Config Keys:** Four configuration keys (`ultra_fast_enabled`, `mqtt_topic_prefix`, `mqtt_publish_all`, `use_ha_mqtt`) were defined as identical string literals in both `const.py` and `config_flow.py`, and two of them a third time in `services.py` where nothing used them. Renaming a key in `const.py` would silently not have reached the config flow, so an option could stop taking effect with no error anywhere. The config flow now imports these from `const.py`, and the unused pair in `services.py` is gone along with a stale comment claiming an import cycle that never existed.
- **Consistent Future Annotations:** Added `from __future__ import annotations` to `const.py`, `config_flow.py`, `sensor.py`, `text.py`, and `utils.py` for consistent forward-reference handling and modern type annotations across the integration.
- **Removed a Dead Cache Write on Slot Time Changes:** After writing a charge/discharge slot start or end time, the handler stored the new value in the hub cache under a key (`charge1_start`) that no reader, sensor or entity ever reads. The entry had no effect and is gone. The writable time entities are input fields; the inverter's actual slot times are shown by the corresponding sensors, which the reader refreshes on the next poll.
- **Fast-Poll Listener Active Flag Renamed:** The internal `_is_removed_event` flag in `sensor.py` was inverted (`set()` meant "active"). It is now named `_is_active` and its semantics are explicit, making the cleanup path easier to follow and reducing the chance of mis-reading the listener state.

---

## v3.0.0

> **Home Assistant 2026 readiness:** This release brings the integration in line with the current
> Home Assistant integration requirements (2026) — optional MQTT via `after_dependencies`, explicit
> `integration_type`, a modernized options flow, config-entry `runtime_data`, and the current
> config-entry entity callbacks — without changing any entity IDs, so existing automations and
> dashboards keep working.

### Added New Sensors

- **Inverter/Battery Setpoint Registers (0x4023-0x4030):** New reader `read_inverter_settings_data` exposes previously unread registers as sensors: `InvDisPowerSet`, `InvChgPowerSet`, `BatDisCurrSet`, `BatChgCurrSet`, `BatStatusDisp`, `BatProtocolSet`, `BatChgSocUpLimit`, `BatDisSocDowLimit`, `BatDODSet`, `BatResSoc`, and `MeterModeSet`. These closed a previously unread gap between `realtime_data` (ending at `0x4016`) and `additional_data_4` (starting at `0x4031`). `BatDisCurrSet` (`0x4025`) and `BatChgCurrSet` (`0x4026`) 

### Added
- **Daily Exclusion-List Auto-Reset:** Unsupported register block exclusions now reset automatically every 24 hours. This allows firmware updates (e.g. overnight) to take effect without requiring an HA restart, and prevents permanent blocking of registers that may be added in future updates.

### Improved

- **Register Block Exclusion Resilience:** The permanent exclusion mechanism for unsupported register blocks (e.g. `additional_data_3_2` on certain H1/H2 hardware) is now more resilient to firmware updates and temporary network issues. Blocks are re-tested daily instead of remaining excluded until HA restarts.


### Fixed

- **MQTT Is Now an Optional Dependency:** `mqtt` was declared as a hard `dependencies` entry in the manifest, which forced Home Assistant's MQTT integration to be set up before this integration could load — even though MQTT here is entirely optional (internal Paho client, HA MQTT, or none). It is now an `after_dependencies` entry, so the integration loads without HA MQTT configured and still switches to the HA MQTT strategy automatically once that integration loads later.

- **Inverter Card: Opening a Slot No Longer Activates It (v1.3.0):**
In the Lovelace card, expanding a charge/discharge slot to edit it is now separate from activating it. Clicking the slot header only expands/collapses the editor (no register write); the checkbox is a dedicated per-slot activation that writes the time-enable bit. Previously slots 2-7 wrote the enable bitmask the moment they were opened, a slot counted as "enabled" as soon as any of its time/power fields had a pending write, and activating another slot could clobber (deactivate) a just-activated slot because the new mask was based on the lagging sensor value. The enable state now reflects only the hardware bitmask (optimistically the pending activation write), and activation reads the last written mask to avoid lost updates.

- **MQTT Strategy No Longer Gets Stuck After a Config Change:**
The MQTT publisher's `stop()` used to detach its component-loaded listener, but it was also called on every strategy/config switch in `update_config`, not just on unload. Once detached, the publisher could no longer notice HA's MQTT integration loading later, so the strategy stayed stuck on `NONE`/`PAHO` until the integration was reloaded. Client shutdown and listener teardown are now split (`stop_paho()` vs. `stop()`); config switches only stop the Paho client and keep the listener alive, so switching to HA MQTT after a later load works again.

- **Editing a Charge/Discharge Slot No Longer Re-Enables It:** Previously, changing any field of a time slot (start/end time, day mask or power percent) unconditionally set that slot's bit in the `charge_time_enable`/`discharge_time_enable` bitmask. A slot the user had intentionally disabled reappeared as active whenever its values were adjusted. Slot edits now leave the enable bitmask untouched; enabling/disabling a slot is done solely through the dedicated time-enable entity.

- **Fast-Poll Sensors Ignored Disabled-by-Default Setting:** The fast variant of a fast-poll sensor forced `entity_registry_enabled_default = True`, so sensors that are disabled by default (or that the user intentionally disabled in their base description) reappeared as an enabled "Fast …" entity. Fast variants now inherit the base sensor's enabled-default.

- **Passive Battery Block Never Excluded on Unsupported Firmware:** `read_passive_battery_data` (register block `0x3636`) swallowed the internal `BlockUnsupportedError`, so on devices that do not serve this block the hub retried it every 60 s poll cycle and logged repeated errors indefinitely. The error is now propagated so the block is permanently excluded after 3 consecutive rejections (with daily re-test), consistent with all other register blocks.

- **Circuit Breaker Stuck in HALF_OPEN:**
Fixed a bug where the Modbus circuit breaker could remain permanently in the HALF_OPEN state if a recovery probe reached the device but raised a non-connection error (e.g. an unsupported register or IO error). In that case every subsequent Modbus call was rejected with "Circuit Breaker is HALF_OPEN (probe in progress)" until the integration was reloaded. The breaker now correctly closes when the probe proves the connection is healthy, letting the non-connection error propagate normally.

---

## v2.9.1

- **Permanent Block Exclusion for Unsupported Registers (Issues #177, #180, #183):** Register blocks that are not served by the device firmware (e.g. `additional_data_3_2` on SAJ H1 models and certain H2 hardware variants returning `ExceptionResponse` with code 65 or similar) are now automatically and permanently excluded from polling after 3 consecutive rejections. Previously, each poll wasted up to 10+ seconds on retries and filled the log with retry warnings before the circuit breaker opened and blanked all entities. Now: the first 3 rejections are logged at DEBUG level; on the 3rd, a single WARNING is emitted (`Block … permanently disabled: not supported by this device firmware`) and the block is skipped for the remainder of the session. No manual configuration or source-code edits required.
- **Non-retriable ExceptionResponse:** All `ExceptionResponse` codes returned by the device (except code 4 — "Slave Device Failure", which may be transient) are now treated as deterministic rejections and raise immediately without retrying. This eliminates the 3-attempt backoff loop (previously ~10 s) whenever a device signals an unsupported register.

### Performance & Architecture
- **Per-Inverter Reconnect Lock (Multi-Inverter)**: The in-retry reconnect handler used a module-level reconnect lock/event shared across every configured inverter, so a hanging reconnect on one device stalled reconnect handling for all of them. Reconnect now takes the per-connection socket lock instead, so each inverter recovers independently — and, because it is the same lock reads/writes use, the socket can no longer be closed under an in-flight operation.
- **Unified Modbus Socket Lock (Reads/Writes/Reconnect)**: Reads and writes previously used two independent locks, so a poll cycle and a register write could touch the same `AsyncModbusTcpClient` socket at the same time — pymodbus cannot serve concurrent operations on one TCP connection, which could mix up request/response pairs and corrupt entity values under load. A single per-connection socket lock (owned by the connection manager) now serialises all reads, writes and the hub-level reconnect, and the reconnect holds that lock while closing/re-opening the socket so it can no longer be torn down under an in-flight operation. Writer priority and the ultra-fast skip logic are unchanged.
- **Direct Writes to Packed Slot Registers Rejected**: Extended the read-modify-write guard in `hub._write_register` beyond the two merge-locked state/mask registers (`0x3604`/`0x3605`) to also cover all packed charge/discharge slot registers (day-mask in the high byte, power-percent in the low byte). A direct write to these would clobber the sibling field; such calls now raise instead, forcing the safe `merge_write_register` path. Defensive hardening — no current caller triggered this, and all legitimate merged writes are unaffected.
- **Lock Management & Deadlock Prevention**: Replaced `threading.Lock` with `asyncio.Lock` in `hub.py`. Eliminated potential deadlocks when using nested `_lock_order_guard` and `_write_lock` combinations in the read-modify-write path.
- **Entity State Updates (Fast-Poll)**: Overhauled `_cleanup_fast_listener` in `sensor.py` using a thread-safe `asyncio.Event` to eliminate race conditions and database-heavy double registrations during entity reloads.
- **UI Responsiveness (Dual-Debounce)**: Re-wrote optimistic UI state flushes in `charge_control.py`. Immediate UI confirmation happens after 200 ms (`_FIRST_FLUSH_DELAY`), while rapid sequential slides/clicks are throttled at 500 ms.
- **Queue Stall Prevention**: Capped the exponential backoff for failing Modbus writes in `charge_control.py` to a maximum of 2 seconds (with random jitter) instead of stalling the command queue for up to 7 seconds.
- **Cache Eviction Fix**: RMW-Lock cache limit (64 locks) logic is now completely robust, leveraging LRU and TTL sweeps combined to smoothly avoid infinite caching and silent eviction failures.
- **Startup Sync Tuning**: Fast-poll loops now explicitly wait for the `EVENT_HOMEASSISTANT_STARTED` event instead of static 30s delays, eliminating boot-sequence race conditions.

### Fixes & Code Quality
- **`AddConfigEntryEntitiesCallback`**: All entity platforms now type their add-entities callback as `AddConfigEntryEntitiesCallback`, the current config-entry-aware variant (no behavior change).
- **Config Entry `runtime_data`**: Per-entry state (the hub and its device info) is now stored in the typed `entry.runtime_data` instead of a manual `hass.data[DOMAIN][entry_id]` dictionary, following current Home Assistant conventions. No user-visible change; simplifies setup/unload and removes global bookkeeping.
- **Modernized Options Flow**: The options flow no longer uses the deprecated `OptionsFlowWithConfigEntry` base class and no longer receives the config entry via its constructor; it uses the `self.config_entry` property provided by Home Assistant (no behavior change).
- **Dropped Deprecated `CONNECTION_CLASS`**: Removed the obsolete `CONNECTION_CLASS` attribute from the config flow; the connection class is already conveyed by `iot_class` in the manifest (no behavior change).
- **Explicit `integration_type`**: The manifest now declares `"integration_type": "hub"` explicitly instead of relying on the default, as recommended by the Home Assistant integration spec (no behavior change).
- **Fast Coordinator Started After Platform Setup**: `start_fast_updates()` now runs after `async_forward_entry_setups` in `async_setup_entry`, so the fast/ultra-fast loop is only started once the entity platforms (and their fast listeners) are registered. Robustness hardening — the first tick was already ≥1 s in the future, so no behavior change in practice.
- **Modernized Type Annotations**: `modbus_readers.py` now uses `from __future__ import annotations` and builtin `dict`/`list` generics instead of `typing.Dict`/`typing.List`, aligning it with the rest of the integration (no behavior change).
- **Future Annotations in `switch.py`**: Added the missing `from __future__ import annotations` import to `switch.py` for consistency with the rest of the integration (no behavior change).
- **HA-Native Flush Scheduling**: The debounced UI state flush in `charge_control.py` now uses Home Assistant's `async_call_later` helper instead of the raw `hass.loop.call_later`/`call_soon` timers, so the scheduled callback is properly tracked and cancelled by HA's event system.
- **Module-Level `random` Import**: Moved the `random` import in `charge_control.py` out of the write-retry loop to module scope (minor cleanup, no behavior change).
- **Correct Fast-Update Debug Log**: The fast-poll debug log (`Fast update for … : old -> new`) printed the new value on both sides because the cached value was overwritten before logging. It now captures the previous value first and shows the real transition.
- **Removed Unused Switch Entity Registry**: The switch platform stored its entities in `hass.data[DOMAIN][entry.entry_id]["entities"]`, but nothing ever read that list. Removed the dead storage, which also prevented the list from growing across failed reloads.
- **Async Unload Robustness**: Wrapped each step in `async_unload_entry` in explicit `try/except` guards to ensure `connection.close()` executes even if tasks like `mqtt.stop()` crash, preventing socket memory leaks.
- **TOCTOU Race Condition**: Fixed a TOCTOU (Time-Of-Check to Time-Of-Use) loop evasion in `_async_update_fast`, ensuring ultra-fast callbacks reliably pause during write operations and catch up correctly via atomic lock flags.
- **Duplicate MQTT Publishing**: Mitigated a bug where fast-poll/ultra-fast sensors were accidentally pushed to the broker twice (once by the fast loop, once via 60s slow loop `mqtt_publish_all`).
- **Decoupling Global State**: Removed instance collision paths by stripping `ModbusGlobalConfig` singletons and pushing host/port contexts directly to the Modbus client objects.
- **API Modernization**: Switched deprecated `async_create_background_task` calls to the standard `async_create_task` HA Core API in `utils.py`.
- **Socket Tear-Down Handling**: Covered bare exceptions (`except Exception: pass`) with correct logger output to catch elusive connection termination errors during cache invalidations.



## Release v2.9.0 – Performance, Architecture & Entity Optimization

### Added

**`number.saj_tou_outside_mode_input` — Register 0x365F**
New writable number entity controlling the inverter mode outside TOU charge/discharge windows.
- `0` = Standby
- `1` = Self Use Mode

**`number.saj_time_bat_dis_input` — Register 0x3660**
New writable number entity to allow or block battery discharging during time-sharing periods.
- `0` = Not allow
- `1` = Allow

Both entities use `allowed_values = [0, 1]` validation and appear in HA under the Config entity category. Corresponding read-only sensor entities (`sensor.saj_tou_outside_mode`, `sensor.saj_time_bat_dis`) are added for dashboard display. Values are read via the existing 60 s `read_passive_battery_data` call (register block 0x3636, count extended from 39 to 43).


### Performance & Architecture
- **Native Asyncio for Modbus:** Eliminated `async_add_executor_job` wrappers for Modbus calls. Pymodbus calls are now executed natively, significantly reducing thread context-switching overhead and latency.
- **Lock Consolidation:** Consolidated redundant read locks into a single `_read_lock` since Modbus polling inherently runs sequentially on the same TCP connection.
- **RMW Lock Garbage Collection:** Added a 1-hour TTL garbage collection for Read-Modify-Write (RMW) locks in `hub.py`. Prevents memory leaks for rarely accessed UI configuration registers.
- **Entity Deduplication (Fast-Poll):** Fixed the creation of duplicate entities for high-frequency sensors. Now registers exactly one sensor entity per configure metric, automatically plugging into the fast-poll routine if enabled.
- **MQTT Rate-Limiting:** Introduced local timestamp tracking in `MqttPublisher` to prevent identical rapid-fire state updates from flooding the Home Assistant event bus in the 1-second ultra-fast mode.

### Stability & Fixes
- **ModbusClient Cache Safety:** Fixed a race condition inside `get_cached_client` by re-evaluating `_connection_healthy` inside the cache lock, eliminating the leakage of stale Modbus connection instances on network drops.
- **Circuit Breaker ModbusIOException:** The `ModbusCircuitBreaker` now properly captures `ModbusIOException`, triggering rate-limits upon Modbus protocol errors.
- **Entity Lifecycle Races:** Fixed double-cleanup bugs in `sensor.py` during plugin teardown utilizing an atomic `_is_removed_flag` boolean to squash double-writes.
- **Thread-safe LRU Eviction:** Fixed read-modify-write (RMW) lock rotation logic in `hub.py` to ensure active locks are never forcibly safely evicted from the LRU cache.
- **Code Quality:** Added full type annotations to `number.py`, stripped obsolete imports (F401), and moved module docstrings to valid module-level targets.

**RMW Lock LRU Eviction** (`hub.py`)
`_rmw_locks` (OrderedDict, cap=64) previously used a `for...else` loop that only evicted unlocked entries. If all entries were locked the dict grew to 65+ entries unboundedly. Now always evicts the oldest entry via `next(iter(...))`, with a WARNING log if the evicted entry was still locked.

**`asyncio.Event` for Removal Guards** (`sensor.py`)
`_is_removed` and `_on_remove_cleanup_registered` were plain `bool` flags, which are not safe in concurrent asyncio code. Both are now `asyncio.Event` objects — the standard Python pattern for inter-coroutine signalling. Eliminates a potential double-cleanup race condition on entity removal.

**Circuit Breaker for Write Operations** (`modbus_utils.py`)
`try_write_registers()` was not protected by the shared `ModbusCircuitBreaker`. Consecutive write failures could spin indefinitely without tripping the breaker. The write path is now wrapped identically to reads: `get_modbus_circuit_breaker().call(operation, should_trip=...)`.

**`_write_done.set()` Exception Safety** (`hub.py`)
The `finally` block of `_write_register()` called `self._write_done.set()` without any guard. An unexpected exception here would propagate out of `finally`, masking the original error. The call is now wrapped in `try/except Exception: pass`.

**`ReconnectionNeededError` Propagation on Reconnect Failure** (`modbus_utils.py`)
When `_on_modbus_retry()` failed to reconnect the Modbus client it only logged a warning and silently continued the backoff loop, so the caller never learned about the persistent connection problem. It now raises `ReconnectionNeededError` immediately, which is the correct signal for the hub to initiate a full reconnect cycle.

**Untracked `asyncio.create_task` Calls** (`charge_control.py`)
Two `asyncio.create_task(...)` calls in `_queue_command_async()` and `process_pending()` created fire-and-forget tasks whose exceptions were silently discarded. Both are replaced with `create_logged_task(self.hub.hass, ..., logger=_LOGGER)` so exceptions are caught and logged by the HA task infrastructure.

**ContextVar Token not Reset in `_async_update_fast` / `_read_registers`** (`hub.py`)
`_CIRCUIT_BREAKER_CTX.set(...)` was called without saving the returned token, making it impossible to restore the previous context value. In nested calls within the same asyncio Task the circuit breaker context was permanently overwritten. Both methods now follow the correct `cb_token = ctx.set(...); try: ...; finally: ctx.reset(cb_token)` pattern.

**MQTT Strategy not Re-evaluated after Late MQTT Load** (`services.py`)
`MqttPublisher._determine_strategy()` cached the selected strategy at startup. If the HA MQTT integration loaded after the SAJ integration (e.g. slow boot), the publisher stayed on the Paho fallback forever. The publisher now subscribes to `EVENT_COMPONENT_LOADED` and forces a strategy re-evaluation when the `mqtt` component becomes available.

**Cache-Cleanup Timer not Restarted on Config Change** (`hub.py`)
The Modbus connection cache cleanup timer (300 s TTL) was created once at startup and never restarted when connection settings changed via Options Flow. Stale cache entries from the old host/port could persist. `update_connection_settings()` now cancels and recreates the timer on every config update.

**`create_logged_task` Used Deprecated `async_create_task`** (`utils.py`)
`hass.async_create_task()` is deprecated since HA Core 2023.6. Migrated to `hass.async_create_background_task(coro, name=name)`. The optional `name` parameter is forwarded so tasks appear with a meaningful label in HA diagnostics.

**Redundant `get_client()` Call in `process_pending_now`** (`hub.py`)
`process_pending_now()` called `await self.connection.get_client()` before delegating to `process_pending()`. The connection is established lazily inside `_write_register → get_client()` anyway, so the pre-call was a no-op that added unnecessary overhead on every switch toggle.

---


## Release v2.8.6 – Code Quality & Refactoring

### Changed

**`number.saj_app_mode_input` now accepts value 12 (AI Saving)**
The `app_mode` number entity previously had `max: 3`, making it impossible to restore AI Saving mode (value 12) from Home Assistant after it was overwritten. The upper bound is now `max: 12`.

To prevent users from accidentally writing undefined intermediate values (4–11), an `allowed_values` whitelist `[0, 1, 2, 3, 12]` has been added. Attempts to set any value outside this list are rejected with an error log and leave the inverter unchanged. Automations that need to restore AI Saving mode can now set `number.saj_app_mode_input` to `12` directly.


**Grid Energy Sensors Enabled by Default**
`Sum All Phases Feed-In Total` (`sensor.saj_sum_all_phases_feed_in_total`) and `Sum All Phases Sell Total` (`sensor.saj_sum_all_phases_sell_total`) are now enabled by default (`enable: True`).

Both sensors are required for the Home Assistant Energy Dashboard:
- **Feed-In Total** → Grid Consumption (import from grid)
- **Sell Total** → Grid Export (feed into grid)

Previously users had to manually enable these entities after installation. Existing installations are unaffected (already-enabled or already-disabled states persist in the HA entity registry).

### Refactoring

**Lint Errors Eliminated**
All 40 Ruff lint errors resolved across 7 files: module-level docstring moved before `from __future__` in `hub.py` (21× E402), 8 unused imports removed (F401), undefined name `SAJModbusHub` in `__init__.py` fixed via `TYPE_CHECKING` block (F821), inline `if`/return statements split (E701), unused variable removed (F841).

**Legacy Typing Modernised**
Replaced `Optional[X]`, `Dict[K,V]`, `List[X]`, `Union[X,Y]` from `typing` with native Python 3.10+ builtins (`X | None`, `dict`, `list`, `X | Y`) in `hub.py`, `charge_control.py`, `modbus_utils.py` and `services.py`.

**Type Hints Added to `number.py`**
`number.py` was the only file with 0% type hint coverage. All 5 functions/methods now fully annotated including the HA platform signature (`HomeAssistant`, `ConfigEntry`, `AddEntitiesCallback`).

**Generic `CircuitBreaker` Base Class**
Extracted shared circuit breaker logic (~40 duplicate lines) into a single `CircuitBreaker` base class in `modbus_utils.py`. `ModbusCircuitBreaker` and `MqttCircuitBreaker` are now slim two-line subclasses with unchanged defaults and identical runtime behaviour. Also fixes an f-string log call to use `%s` format.

**`hub.__init__()` Split into Focused Helpers**
The 126-line `__init__` has been reduced to ~74 lines by extracting three private methods:
- `_init_locks()` — all `asyncio.Lock` / `Event` / `OrderedDict` objects
- `_init_fast_poll_state()` — fast/ultra-fast callback handles and listener registry
- `_init_charge_control()` — `ChargeSettingHandler`, pending states, setters, cache cleanup timer

**`DEFAULT_CONFIG_SCHEMA` Constant Extracted**
The 12-key config-defaults dict was duplicated verbatim in `hub.__init__()` and `async_update_options()` in `__init__.py` (with minor inconsistencies: raw strings vs. constants, `1883` vs. `DEFAULT_MQTT_PORT`). Both are now replaced by a single `DEFAULT_CONFIG_SCHEMA: dict[str, Any]` constant in `const.py`.
Also moved from `hub.py` to `const.py`: `CONF_ULTRA_FAST_ENABLED`, `CONF_MQTT_TOPIC_PREFIX`, `CONF_MQTT_PUBLISH_ALL`, `CONF_USE_HA_MQTT`, `DEFAULT_MQTT_PORT`, `DEFAULT_MQTT_TOPIC_PREFIX`. Removed local redefinitions of `DEFAULT_MODBUS_PORT` and `DEFAULT_SCAN_INTERVAL` that duplicated existing `const.py` values.

**`_determine_strategy()` Refactored into Pure Helpers**
Extracted two single-responsibility helpers from the 60-line strategy method in `services.py`:
- `_is_ha_mqtt_available()` — single source of truth for HA MQTT component check (was duplicated inline)
- `_select_strategy(clean_host)` — pure priority logic returning a strategy constant; no side-effects

`_determine_strategy()` now only handles caching, host normalisation, logging, and assignment. No behaviour changes.

**`_async_update_fast()` Split into Focused Helpers**
The 97-line monolithic fast-poll method has been refactored into three single-responsibility helpers:
- `_run_fast_modbus_read(client, lock, ultra)` — Modbus read with one-shot retry; returns `None` on double failure
- `_publish_fast_mqtt(fast_data)` — delegates MQTT publishing
- `_notify_fast_listeners()` — notifies HA entity callbacks (10 s loop only)

`_async_update_fast()` is now a lean ~45-line orchestrator. No behaviour changes.


---

## [v2.8.5]

## Stability & Code Quality

This version closes multiple potential data corruption and race condition issues and improves the robustness of the entire polling system.

### Key Fixes

**Data Corruption from Write/Read Conflicts Prevented**
A timeout while waiting for a write operation to complete previously allowed a Modbus read to start anyway – potentially while the socket was still occupied by a write. The read is now aborted instead of proceeding.

**Race Condition in Cache Updates Fixed**
`_update_cache()` in `charge_control.py` was writing to `inverter_data` without a lock. This could cause inconsistent states when slow or fast polls were running concurrently. All 7 call sites now use `_data_lock`.

**Double Reconnect in Fast Poll Removed**
Every error in fast poll was calling `reconnect()` twice – once internally and once in the outer handler. This behavior is now correct.

**TOCTOU Gap in Ultra-Fast/Write Conflict Closed**
A write could start exactly during `await get_client()` and occupy the socket. A second guard immediately after `get_client()` closes this timing window.

**Unhandled Background Task Errors Now Visible**
Exceptions in background tasks disappeared silently. New `create_logged_task()` helper logs all errors including full stack trace.

### Further Improvements

- **Static Inverter Data (Serial Number, Firmware) Refreshed Hourly** – Changes after a firmware update are picked up without HA restart
- **Per-Instance Circuit Breaker**: A failed inverter no longer blocks a second independently configured inverter
- **Connection Cache TTL** reduced: 60 s → 30 s, health-check interval 30 s → 5 s – silent disconnects are detected faster
- **LRU Limit for Internal RMW Locks** now enforced (previously only WARNING log)
- **Lock-Order Guard** now covers fast/ultra-fast polling – potential deadlocks are detected earlier

### Fixed
- **`_write_done` timeout raises instead of proceeding** (`hub.py`): `_read_registers()`
  caught `asyncio.TimeoutError` after the 5 s `_write_done` guard and silently continued
  with the Modbus read while a write might still be using the socket.
  Now raises `RuntimeError` instead, propagating the error to the caller so the read
  is cleanly aborted rather than risking a corrupted Modbus frame (F10).
- **Dead code removed** (`hub.py`, `modbus_utils.py`):
  - `hub.py`: `_process_reader_result()` was never called after the reader loop
    was refactored; method deleted (F14).
  - `modbus_utils.py`: `ensure_client_connected()` and `connect_if_needed()` were
    "backward compatibility wrappers" with no remaining callers; both functions
    and their section comment deleted (F14).

---

### Changed
- **`reader_groups` promoted to module constant** (`hub.py`): The 7-element reader-group
  list was re-created as a local variable on every 60 s slow-poll cycle.
  Moved to a module-level constant `_READER_GROUPS`; `_run_reader_methods()` now
  iterates the shared constant instead (F16).
- **Document `pv1Power`/`pv2Power` update frequency** (`hub.py`): Added a comment
  in `FAST_POLL_SENSORS` clarifying that these two keys are populated by
  `read_additional_modbus_data_1_part_1` (read in the 10 s fast loop) but not
  in the 1 s ultra-fast loop (which only reads `part_2`). They therefore update
  at 10 s in fast mode and at 60 s in ultra-fast mode (F17).
- **Lock-Order Guards for Fast/Ultra-Fast poll** (`hub.py`): `_async_update_fast()` lacked
  a `_lock_order_guard` context, so nested lock acquisitions in the fast/ultra-fast path
  were invisible to the deadlock-detection mechanism.
  Added `async with self._lock_order_guard("fast" | "ultra_fast")` wrapping the read
  and result-processing block, consistent with the existing `"slow"` guard in
  `_run_reader_methods()` and `"write"` guard in `_write_register()` (F8).
- **`_rmw_locks` hard LRU cap** (`hub.py`): The dynamic RMW lock dict was guarded only by
  a `WARNING` log when reaching 64 entries; the dict continued to grow unboundedly.
  Changed to `OrderedDict` and added LRU eviction: when the capacity limit is reached,
  the oldest unlocked entry is removed before inserting the new address.
  Every cache hit calls `move_to_end()` to track recency.
  If all 64 entries happen to be locked simultaneously, a `WARNING` is emitted instead
  of evicting an in-use lock (F7).
- **Static Inverter Data TTL** (`hub.py`): `_inverter_static_data` (serial number, firmware
  version, model) was loaded only once and held indefinitely. A `_STATIC_DATA_TTL = 3600 s`
  constant and a `_inverter_static_data_loaded_at` monotonic timestamp are introduced.
  The cache is now refreshed every hour, picking up firmware updates or inverter
  replacements without requiring a Home Assistant restart.
  On read failure the timestamp is still recorded, so the next retry is deferred by 1 h
  instead of hammering the bus every 60 s (F3).
- **Per-Instance Circuit Breaker** (`modbus_utils.py`, `services.py`, `hub.py`):  
  The global `_MODBUS_CIRCUIT_BREAKER` module singleton is replaced by a per-instance  
  `_circuit_breaker` member on `ModbusConnectionManager`.  
  A `ContextVar` (`_CIRCUIT_BREAKER_CTX`) propagates the active breaker through the  
  coroutine call chain (readers, `try_read_registers`) without changing all function  
  signatures. Hub.py sets the ContextVar at each read entry point (`_run_reader_methods`,  
  `_async_update_fast`, `_read_registers`).  
  Effect: a tripped breaker for one failing inverter no longer blocks reads/connects  
  for a second independently configured inverter (F13).
- **Connection Cache TTL optimised** (`modbus_utils.py`, `services.py`, `hub.py`):  
  Reduced `ConnectionCache` default TTL from 60 s to 30 s and health-check interval  
  from 30 s to 5 s for faster detection of silent disconnects.  
  Added `notify_error()` to `ConnectionCache` and `ModbusConnectionManager`: sets  
  `_cache_expiry = 0` immediately so concurrent tasks no longer receive the stale  
  cached client during the window between a read failure and `reconnect()` completing.  
  `hub.py` calls `notify_error()` before every `reconnect()` call (F5).


### Fixed
- **Cache Update Lock Safety** (`charge_control.py`): `_update_cache()` is now `async` and  
  always acquires `_data_lock` before writing to `inverter_data`; all 7 call sites updated.
  Direct dict write in `_set_app_mode` likewise wrapped in `_data_lock`.  
  Prevents race condition between write operations and the slow/fast poll loops (F11).
- **Double Reconnect in Fast Poll** (`hub.py`): v2.8.4 added `raise` in the inner
  `except ReconnectionNeededError` handlers, but the preceding `await reconnect()` call
  remained, causing a double-reconnect on every fast-poll error.
  These redundant `reconnect()` calls are now removed; only the outer handler reconnects (F12).
- **TOCTOU Write/Ultra-Fast Conflict** (`hub.py`): v2.8.4 added a `_write_done` check
  *before* `get_client()`. However, a write could still start during the `await get_client()`
  coroutine, leaving the socket exposed. A second guard immediately after
  `await get_client()` closes this race window (F19).
- **Unhandled Background Task Exceptions** (`utils.py`, `hub.py`, `services.py`):  
  Introduced `create_logged_task()` helper that wraps `hass.async_create_task()` with a  
  done-callback logging any unhandled exception (incl. full stack trace).  
  Replaced all 5 bare `async_create_task()` calls in `hub.py` and `services.py` (F18).
- **Silent Empty Fast Poll Results** (`hub.py`): Added `WARNING` log when the fast poll  
  returns an empty result dict, and a separate warning when none of the returned keys  
  match `FAST_POLL_SENSORS` (F4).

### Changed
- **Remove dead `CRITICAL_READER_GROUPS` code** (`hub.py`): The `if group_idx in CRITICAL_READER_GROUPS` /  
  `else` branches in `_run_reader_methods()` were identical; collapsed into a single loop.  
  `CRITICAL_READER_GROUPS` constant removed. Reader error log now includes `method.__name__` (F6/F15).


## [v2.8.4]

### Fixed
- **Modbus Circuit Breaker**: Add a shared circuit breaker for Modbus reads/connects to reduce repeated failure storms and improve recovery.
  - `modbus_utils.py`
  - `services.py`
- **Fast Cache Safety**: Protect inverter cache updates and fast listener iteration against concurrent access.
  - `hub.py`
- **Ultra-Fast Reconnect Handling**: Re-raise `ReconnectionNeededError` during fast poll retry path.
  - `hub.py`
- **Paho Circuit Breaker**: Route internal MQTT publishes through the circuit breaker.
  - `services.py`
- **Write-Done Timeout**: `_read_registers` now uses a bounded `asyncio.wait_for` (5 s) on `_write_done` instead of an unbounded wait, preventing a theoretical infinite hang on write cancellation.
  - `hub.py`
- **RMW Locks Bound Guard**: `merge_write_register` logs a WARNING when `_rmw_locks` exceeds 64 entries to surface unexpected register iteration bugs.
  - `hub.py`
- **Connection Cache Race**: Serialize client cache access to avoid stale Modbus clients under concurrent load.
  - `services.py`
- **Write/Read Coordination**: Ultra-fast polling waits for writes and schedules a catch-up update; reads no longer busy-wait.
  - `hub.py`


### Changed
- **Remove dead `_write_in_progress` flag**: Flag was set/cleared in `_write_register` but never read anywhere – all write/read coordination already uses the `_write_done` asyncio Event. Removed to reduce misleading state.
  - `hub.py`
- **Ultra-Fast Mode**: Disable 10s fast polling when 1s ultra-fast mode is enabled to avoid read bursts.
  - `hub.py`

- **Cache Cleanup**: Periodic cleanup of stale Modbus cache entries and disconnected clients.
  - `modbus_utils.py`
  - `services.py`
  - `hub.py`

- **Config Cache**: Consolidated option/data lookups into a single cached read in hub and options update.
  - `hub.py`
  - `__init__.py`
  - `utils.py`

- **Lock Order Guard**: Added lock ordering warnings for nested Modbus access paths.
  - `hub.py`

- **Sequential Modbus Reads**: Enforced sequential reads for all reader groups to avoid parallel Modbus access.
  - `hub.py`

- **Reader Lock Consistency**: Slow polling reader groups now share the same lock to avoid ad-hoc lock usage.
  - `hub.py`



## [v2.8.3]

### Fixed
- **Runtime Safety**: Removed unsafe import-time type annotation and made fast-poll sensor updates HA-compatible.
  - `__init__.py`
  - `sensor.py`
- **Pending State Cleanup**: Normalized pending flag cleanup for passive mode paths.
  - `charge_control.py`
- **Options Interval Apply**: Reschedule coordinator when `scan_interval` changes so options take effect immediately.
  - `hub.py`
- **RMW Locking**: `merge_write_register()` uses per-address locks for non-merge registers to avoid lock re-entry/deadlocks.
  - `hub.py`

### Changed
- **Register RMW Consolidation**: Unified read-modify-write path via hub merge write to reduce duplication.
  - `charge_control.py`
- **Charge Control Helpers**: Centralized integer coercion and write+cache flow for schedule and setting updates.
  - `charge_control.py`
- **Schedule Readers**: Unified charge/discharge schedule decoding into a shared helper.
  - `modbus_readers.py`
- **Options Flow Simplification**: Removed direct entry data updates in options flow to avoid double-apply behavior.
  - `config_flow.py`
- **Host Uniqueness Check**: Duplicate-host detection now respects values stored in options (options -> data).
  - `config_flow.py`
- **Fast Poll Coverage**: Added `pv1Power`/`pv2Power` to 10s fast polling and included part 1 data in the fast loop.
  - `hub.py`


## [v2.8.2]

### New Features
- **Duplicated Fast-Poll Entities**: Each fast-poll sensor now creates two entities:
  - Normal entity (e.g., `sensor.saj_pvpower`): normal (60s) updates **with** database recording
  - Fast variant (e.g., `sensor.saj_fast_pvpower`): 10s updates **without** database recording
  - Fast variants use `state_class = None` to prevent database flooding while maintaining live UI updates
  - Fast variants are always enabled by default, even if the normal entity is disabled
- **Config Value Utility**: Centralized configuration value retrieval

  - New `utils.py` module with `get_config_value()` function
  
  - Eliminates code duplication across `hub.py`, `__init__.py`, and `config_flow.py`
  - Single source of truth for config value retrieval (options → data → default)

### Fixed
- **Passive Charge Enable Number Entity**: Setting the number entity no longer automatically changes AppMode
  - Users can now freely switch between Standby (0), Discharge (1), and Charge (2) while remaining in Passive Mode (3)
  - Switches continue to automatically manage AppMode:
    - Charging/Discharging switches: AppMode = 1 (Force Charge/Discharge) on activation
    - Passive Charge/Discharge switches: AppMode = 3 (Passive) on activation
    - All switches restore previous mode on deactivation
  - Fixes issue where setting Passive Charge Enable to 0 would unexpectedly switch back to Self-use Mode

### Changed
- **Code Quality Improvements**:
  - Removed ~44 lines of duplicated `_get_config_value()` implementations
  - Consolidated all config value access through centralized utility function
- **Slot Entity Generation Utility**: Refactored charge/discharge slot entity creation
  - New `generate_slot_definitions()` function in `utils.py` generates all 28 slot entities (14 number + 14 text)
  - Eliminated ~126 lines of duplicated loop code from `number.py` and `text.py`
  - Centralized slot definition logic for easier maintenance and future changes

  - revert passive charge/discharge power to 100% (max input value 1100)
---

## [v2.8.1] 

### Fixed
- **Charge Slot Logic**: Fixed incorrect handling of Slot 1 (Bit 0) in charge/discharge control. All slots (1-7) are now treated identically as a 7-bit mask in registers 0x3604/0x3605.
- **Modbus Reconnect**: Critical readers now properly trigger a reconnection sequence upon connection failure instead of swallowing the error.
- **Poll Performance**: Non-critical reader groups now use independent locks, allowing `asyncio.gather` to execute Modbus requests truly in parallel (client permitting).
- **Partial Modbus Data Loss**: `_read_modbus_data()` now returns `(data, errors)` so single-field decoding issues no longer wipe the entire block and the log reports exactly which registers misbehaved.
- **Register 0x3604/0x3605 Guard**: Direct writes to the shared state/mask registers are rejected unless performed through `merge_write_register()`, preventing accidental clearing of the charging state during slot updates.
- **Fast Listener Cleanup**: Sensor entities now deregister their fast-poll callbacks via an `async_on_remove` hook, so disabling/removing an entity immediately stops 10 s updates and avoids race conditions or log spam from stale listeners.
- **Charge Queue Shutdown**: The charge/discharge command handler now cancels and drains its queue cleanly on reload/unload, eliminating zombie tasks that previously kept running after the integration restarted.
- **AppMode-Aware Switches**: Charging/discharging switches once again validate that `AppMode` (0x3647) equals `1` in addition to the bitmask registers.

### Changed
- **Charge/Discharge Power Percent**: Increased both the HA number entities and the inverter card sliders to allow 0‑100 % instead of capping at 50 %, aligning the UI with the inverter’s actual power scaling.


## [v2.8.0]

### New Features
- **Passive Charge/Discharge Switches**: Added dedicated switches for passive charge and discharge modes , explained here https://github.com/stanus74/home-assistant-saj-h2-modbus/discussions/105

### Changed

*Read >* https://github.com/stanus74/home-assistant-saj-h2-modbus/issues/141


- **Dedicated Write Lock**: Implemented a dedicated write lock with priority over read operations. Write operations no longer wait for read operations to complete, and ultra-fast polling (1s) is skipped during write operations to prevent lock contention and improve performance.
- **Charge Control Simplification**: Removed complex locking mechanisms and artificial delays. The integration now updates the internal cache immediately after a successful Modbus write, providing instant feedback in the UI (Optimistic UI).

- and some more code refactoring


## [v2.7.2]
  
### New Features
- **Ultra Fast Polling (1s)**: Added a new "Ultra Fast" mode that polls critical power sensors every second.
- **Direct MQTT Configuration**: Added specific configuration fields (Host, Port, User, Password) for an MQTT broker in the integration options.

  - Added configurable MQTT topic prefix for fast sensor updates.
  - Introduced option to publish the full sensor cache on each main interval.

- **Internal MQTT Client**: Implemented a fallback internal MQTT client. If the Home Assistant MQTT integration is not found, the integration connects directly to the configured broker to publish fast-poll data.


### Improvements
- **Database Protection**: When "Ultra Fast" mode is enabled, Home Assistant entities are *not* updated every second to prevent database flooding. Data is published exclusively to MQTT. Regular entities still update at the standard scan interval (default 60s).
- **Dynamic Reconfiguration**: Changing MQTT settings or polling modes in the options flow now immediately applies changes (restarts clients/timers) without requiring a full restart.

### Fixed
- **CoreState Compatibility**: Fixed a crash on startup/reload caused by `CoreState.RUNNING` vs `CoreState.running` enum changes in newer Home Assistant versions.

## [v2.7.1]

### Changed
- **Flexible Schedule Updates**: Removed the strict validation requiring Start, End, and Power to be set simultaneously. Users can now update individual schedule parameters (e.g., only Start Time) independently.
- **Refactored Charge Control**: Replaced dynamic method generation ("magic") in `charge_control.py` with explicit dictionary-based lookups. This improves code readability, debuggability, and static analysis support.

- **Single Value Updates**: Resolved where updating a single parameter (like Power %) without changing others was ignored. This should prevent incorrect time frames.
It is important to always check the start and end times.

### Fixed
- **Configuration Persistence**: Fixed a bug where connection settings (Host, Port) changed via the Options Flow were ignored upon restart, reverting to the initial configuration.
- **Options Flow Defaults**: The configuration options form now correctly displays the currently active settings instead of defaults.


## [v2.7.0]

### New Inverter Card Version 1.2.1

- **Enhanced UI Visualization**: Active slots are now clearly highlighted with green indicators and background styling for better visibility.
- **Instant Write Operations**: Settings changes are now written immediately to Modbus, improving responsiveness.

### Configuration

- **Fast Polling Toggle**: Added a new configuration option to enable/disable high-frequency data updates (Fast Poll). Default is set to `False` to reduce bus load.

### Improved
- **Modernized Hub Initialization**: The integration now fully utilizes Home Assistant's `ConfigEntry` for configuration management. This aligns the code with HA best practices, improves maintainability, and simplifies the internal setup process.
- **Code Simplification**: Removed redundant internal methods and simplified logic to reduce code complexity and potential sources of error.

### Performance
- **Optimized Logging**: Standardized all logging calls to use `%s` placeholders instead of f-strings. This improves performance by avoiding unnecessary string operations when logging at a less verbose level.
- **Reduced Redundant Operations**: Eliminated a redundant connection check within the main data update cycle, leading to a minor performance gain.
- **Optimized Memory Usage**: Moved Modbus decoding maps to static constants to prevent unnecessary memory allocation during every poll cycle.

- Reduced Modbus operations per cycle: 17 → 16
- Static data no longer polled every scan interval
- Optimized skip_bytes usage for register gaps

### Robustness
- **Enhanced Error Handling**: Implemented `try...except...finally` blocks in critical connection management functions. This ensures that system states (like the `_reconnecting` flag) are always reset correctly, preventing potential deadlocks and significantly improving the overall stability of the integration.
- **Event Loop Protection**: Migrated Modbus communication to run in a separate thread executor using synchronous `ModbusTcpClient`. This ensures that network delays or timeouts no longer freeze the Home Assistant core loop.

### Fixed
- **Integration Reload**: Fixed a `NoneType` error occurring during integration reload or unload due to the synchronous Modbus client's close method not being awaitable.
- **Executor Job Arguments**: Fixed a `TypeError` in `async_add_executor_job` by correctly using `functools.partial` to pass keyword arguments (like `address` and `count`) to the Modbus client methods running in the executor.

### Added
- **Full Charge/Discharge Schedule Support**: All 7 time slots for charging and discharging
  - 28 new charge sensors (`charge2-7`: start/end time, day mask, power percent)
  - 28 new discharge sensors (`discharge2-7`: start/end time, day mask, power percent)
  - All schedule sensors enabled by default

### Changed
- **Optimized Modbus Communication** (~15-20% traffic reduction):
  - Static inverter data cached (read once at startup)
  - Consolidated register reads: Charge (23), Discharge (21), Passive/Battery/Anti-Reflux (39)
  - Removed duplicate `read_anti_reflux_data` function

---

# Changelog (v2.7.4) - Refactoring for HA 2025 Standards

### Refactoring and Improvements:
- **Centralized MQTT Constants**: MQTT constants (`CONF_MQTT_TOPIC_PREFIX`, `CONF_MQTT_PUBLISH_ALL`) moved to `const.py`.
- **Optimistic Overlay Removed**: Unused optimistic overlay feature removed from `hub.py` and `charge_control.py`.
- **Pending States Simplified**: Redundant initialization of pending states in `charge_control.py` removed.
- **Lock System Consolidated**: Redundant `_read_lock` removed from `hub.py`.
- **Helper Methods Centralized**: `_write_register` and `_read_registers` moved from `hub.py` to `ModbusConnectionManager` in `services.py`.
- **Redundant Variables Removed**: Unused `_warned_missing_states` removed from `hub.py`.
- **Code Documentation Improved**: Docstrings added/enhanced in `hub.py`.
- **Circular Dependencies Managed**: `TYPE_CHECKING` import in `charge_control.py` confirmed as standard practice.
- **Config Handling Refactored**: Configuration passing reviewed and deemed appropriate.
- **Architectural Review**: Integration design assessed against HA 2025 standards, confirming adherence to best practices.

# Changelog (v2.7.3)
- Added more charging slots (all 7)
- Fixed minor error

---

# Changelog (v2.6.4)

## ⚠️ Important Notice – New InverterCard Version

### To avoid inconsistent system states caused by using the **InverterCard simultaneously in a browser and the Home Assistant smartphone app**, the card has been reworked.

### 🔁 Cache Notice – Required After Updating the InverterCard:

##### 📱 **For Home Assistant App Users (Smartphones):**

The app uses an internal browser engine that caches JavaScript files.
➡️ You **must clear the app’s data and cache** via your **phone settings**:
Go to *Apps → Home Assistant → Storage → Clear Cache and Data*.
⚠️ You will need to **log in again** afterwards.
**Skipping this step may result in a broken or outdated InverterCard!**

##### 🖥️ **For Browser Users (Desktop or Mobile):**

1. Press **F12** (opens Developer Tools)
2. Go to the **“Network” tab**
3. Enable **“Disable cache”**
4. Reload the page with **F5**

✅ Make sure the **correct InverterCard version number** appears in the card header.
**❌ If it doesn't, you're still using a cached (old) version.**

---

#### 🔧 New Behavior:

* Values for time and power must always be set (overwrite default).

* These are also written without activating/deactivating the charge/discharge button.

### Discharging Switch State Fix

- **Discharging Switch showed incorrect state**: The switch displayed "ON" when only register 0x3605 (Discharge Slots Bitmask) was set, but AppMode (register 0x3647) was still at 0
  - `switch.py`: `is_on` property now checks BOTH registers (discharging_enabled > 0 AND AppMode == 1)
  - Removed blocking `asyncio.run_coroutine_threadsafe()` calls → Reads directly from cache (synchronous, fast)
  - No more "took 1.001 seconds" warnings
