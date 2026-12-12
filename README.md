# Yamaha DME for Home Assistant

Control a Yamaha **DME64N, DME24N or DME Satellite** from Home Assistant over the RS-232C
*DME Remote Control Protocol* (V3.1). Any parameter you register in DME Designer's
**Remote Control Setup List** becomes a Home Assistant entity. Changes made on the DME
(front panel, DME Designer, scene recall, GPI) show up in Home Assistant right away, with no polling.

## Hardware

* Connect to the DME's rear **REMOTE** port with a **crossover (null-modem)** D-sub 9 cable
  (RxD/TxD crossed). A USB-serial adapter on the Home Assistant host is fine.
* On the DME, set the remote port to RS-232C:
  * DME64N/24N firmware 3.5 or older: *Utility → Misc → Remote = "Remote Ctrl (232C)"*
  * firmware 3.8 or newer: *Utility → Remote → Rmt Ctrl = "Remote (RS-232C)"*
* The serial settings are fixed by the DME (38400 baud, 8N1, no flow control). You don't configure them.
* A network serial bridge (e.g. ser2net) also works: enter `socket://host:port` as the port.

## Installation

HACS → *Custom repositories* → add `https://github.com/greatmastix/Yamaha-DME-Homeassistant`
(category *Integration*), install **Yamaha DME**, restart Home Assistant, then
*Settings → Devices & services → Add integration → Yamaha DME*. Requires Home Assistant 2026.11+.

## Configuration

1. Pick the serial port. The integration checks that the DME answers.
2. Upload your **DME Designer project** (`.daf`) to import its *Remote Control Setup List*. Save
   the project in DME Designer first, and send it to the DME so both use the same list.
   If the project contains several DMEs, choose the connected one.
3. Review the table. Without a project file, press **+** for each row in DME Designer and
   copy *Index, Function, Parameter, Min, Max* and *Type* as shown there.

| Index | Function | Parameter | Min | Max | Type | Becomes |
|---|---|---|---|---|---|---|
| 1 | Parameter Value Edit | `Component:Main:Fader:1:1:Level` | -13801 | 1000 | dB | number, −138…+10 dB |
| 3 | Parameter Value Edit | `Component:Speaker Processor:Band:1:1:LPFFrequency` | 20 | 20000 | -- | number, Hz |
| 4 | Level Meter | `Component:Audio Detector` | | | | binary sensor (on while above threshold) |
| 5 | Parameter Value Edit | `Component:Audio Detector:Detect:1:1:Threshold` | -90 | 0 | -- | number, dB |

The entity name, unit, scale and type are guessed from the parameter path:

| Parameter ends in / row | Entity |
|---|---|
| `Level`, `Gain`, `Threshold`, … or type *dB* / *Curve Table* | number in dB |
| `Frequency` | number in Hz |
| `On`, `Mute`, `Bypass`, `Polarity`, … or Min 0 / Max 1 | switch |
| `Position`, `Source`, `Select` | select (add *Option labels* such as `Mic, Line, Aux`) |
| Level Meter on an Audio Detector | binary sensor |
| other Level Meter | sensor (loudest channel, dB) |

Use the optional columns to override a guess. **Scale** is the protocol value per displayed
unit. Rows of type *dB*, and other dB rows with a range beyond ±200 (e.g. an EQ gain of
−1800…1800), are sent as dB × 100 and default to 100. All other rows default to 1 (e.g. a
threshold of −90…0). To narrow a range, use the same units as DME Designer: `600` for +6 dB.
**Step** sets the slider increment (default 0.1 dB); values are rounded to multiples of it,
e.g. Step 3 gives …, −6, −3, 0, +3 dB.
Set **Entity type** to *Media player* to expose a level as a volume control for media
cards and voice assistants: volume 0–100 % maps linearly onto Min…Max (Curve Table faders
follow the fader position instead), and volume up/down moves by Step.
You can edit the table or import the project again later under the integration's **Configure**
button. Importing again replaces the list, but parameters you already had keep your own range,
name, step and entity type.

The project file only contains numbers for elements and parameters. The names of common ones
are built in (`_PARAMETER_NAMES` in `project.py`); others are imported as e.g.
*Element 4 Parameter 7* and work the same. Give them a name in the table.
Password-protected projects can't be imported.

## EQ card

The integration includes a dashboard card for the DME's parametric EQs. After a restart, add it with
*Edit dashboard → Add card → Yamaha DME EQ*; nothing else has to be installed. Choose any parameter
of an equalizer and the card finds all bands and the low-pass of that component. Bands you add to
the Remote Control Setup List later appear by themselves. Use one card per equalizer.

* Drag a point sideways for frequency and up or down for gain. Values are sent while you drag.
* Double-click a point to set its gain back to 0 dB. Frequency and Q stay as they are.
* The slider (or the mouse wheel over a point) sets Q. Arrow keys work too.
* Add *Frequency, Gain* and *Q* of each band to the Remote Control Setup List. Gain and Q are optional.

```yaml
type: custom:yamaha-dme-eq-card
entity: number.yamaha_dme_speaker_processor_sub_frequency
name: Sub EQ         # default: the component's name
low_pass_slope: 24   # only for drawing
min_frequency: 20    # visible range
max_frequency: 500
```

To choose the entities yourself, list them instead of `entity`:

```yaml
bands:
  - frequency: number.yamaha_dme_speaker_processor_sub_frequency
    gain: number.yamaha_dme_speaker_processor_sub_gain
    q: number.yamaha_dme_speaker_processor_sub_q
low_pass: number.yamaha_dme_speaker_processor_sub_lpf_frequency
```

After an update and restart, pages that are still open offer to refresh themselves to load the new card.

The curve is calculated, not measured. All bands are drawn as bell filters. The gain axis follows the gain entity's Min and Max, so lower
its Max in the table (e.g. to `600` for +6 dB) to limit how much you can boost. The DME sends Q as a position from 0 to 112;
the card shows it as Q 63…0.1. Set `q_range: [Q at Min, Q at Max]` if your parameter differs.

## Level meter card

*Edit dashboard → Add card → Yamaha DME level meters* shows live levels with one bar per channel and
a peak mark. Add the meters to the Remote Control Setup List as *Level Meter* first.

```yaml
type: custom:yamaha-dme-meter-card
entities:
  - sensor.yamaha_dme_sub_pre
  - sensor.yamaha_dme_sub_post
name: Levels
min: -60        # left end of the scale in dB
interval: 100   # fastest time between readings in ms (50-500)
```

* The card smooths the movement between readings, so the bars run slightly behind the sound.
* The DME only sends fast readings while the card is visible, and they bypass the history database.
  The sensors themselves update every 0.5 s as before.
* Every Level Meter in the list shares the serial connection. If the DME can't keep up, readings are
  slowed down after a few seconds, so levels don't lag. Fewer meters in the list allow a faster rate.

## Behaviour and limits

* Only parameters on the Remote Control Setup List (max. 256) can be controlled. The DME can't
  report parameter names or ranges, which is why you enter the table.
* Commands are sent at most every 70 ms and rapid slider moves are merged (the DME needs ≥ 60 ms).
* After a scene recall on the DME, all parameters are read again.
* Entities become unavailable when the DME stops answering and recover automatically.
* Home Assistant startup is never blocked: the connection is made in the background.

## Development

```bash
pip install -r requirements_test.txt
pytest
```

`tests/test_protocol.py`, `test_params.py` and `test_client.py` need only plain Python
(`cd tests && python -m unittest`).
