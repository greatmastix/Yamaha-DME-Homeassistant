/**
 * Yamaha DME EQ card: drag the points of an EQ curve to set frequency and gain.
 *
 * Plain JavaScript without a build step. Looks like Home Assistant's tile card
 * and only uses theme colors. The curve is calculated from the parameter
 * values; it is not measured by the DME.
 */

const HEIGHT = 180;
const PAD = { left: 30, right: 8, top: 10, bottom: 20 };
const FREQ_TICKS = { 20: "20", 50: "50", 100: "100", 200: "200", 500: "500", 1000: "1k", 2000: "2k", 5000: "5k", 10000: "10k", 20000: "20k" };
const NO_GAIN_RANGE = [-18, 18];
const ECHO_GRACE_MS = 600; // keep showing the sent value until the DME's echo arrived

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** Gain in dB of a peaking EQ band at frequency f. */
export function peakingDb(f, center, gain, q) {
  const a = 10 ** (gain / 40);
  const x = f / center;
  const base = (1 - x * x) ** 2;
  return 10 * Math.log10((base + ((x * a) / q) ** 2) / (base + (x / (a * q)) ** 2));
}

/** Gain in dB of a Butterworth low-pass at frequency f. */
export function lowPassDb(f, cutoff, slope) {
  return -10 * Math.log10(1 + (f / cutoff) ** (slope / 3));
}

/** Convert between the DME's Q position and Q; range = [Q at Min, Q at Max]. */
export function positionToQ(position, min, max, range) {
  return range[0] * (range[1] / range[0]) ** ((position - min) / (max - min));
}

const dmeNumbers = (hass) =>
  Object.values(hass.states).filter((s) => s.entity_id.startsWith("number.") && s.attributes.parameter);

/** Find all bands and the low-pass of the EQ component an entity belongs to. */
export function findEq(hass, entity) {
  // "Component:Speaker Processor Sub:PEQ:1:1:Gain" -> "Component:Speaker Processor Sub:"
  const component = hass.states[entity]?.attributes.parameter?.match(/^[^:]+:[^:]+:/)?.[0];
  if (!component) return undefined;
  const device = hass.entities?.[entity]?.device_id; // two DMEs can have components of the same name
  const parameters = new Map(
    dmeNumbers(hass)
      .filter((s) => s.attributes.parameter.startsWith(component) && hass.entities?.[s.entity_id]?.device_id === device)
      .map((s) => [s.attributes.parameter, s.entity_id]),
  );
  const names = [...parameters.keys()].sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
  const bands = names
    .filter((name) => name.endsWith(":Frequency"))
    .map((name) => {
      const band = name.slice(0, -"Frequency".length);
      return { frequency: parameters.get(name), gain: parameters.get(`${band}Gain`), q: parameters.get(`${band}Q`) };
    });
  const lowPass = parameters.get(names.find((name) => name.endsWith(":LPFFrequency")));
  return bands.length || lowPass ? { name: component.split(":")[1], bands, lowPass } : undefined;
}

class YamahaDmeEqCard extends HTMLElement {
  _pending = new Map(); // entity -> value shown until Home Assistant confirms it
  _sending = new Set();
  _selected = 0;
  _related = []; // all numbers of the same DME

  static getStubConfig(hass) {
    const isEq = (s) => findEq(hass, s.entity_id)?.bands.some((band) => band.gain || band.q);
    return { entity: dmeNumbers(hass).find(isEq)?.entity_id ?? "" };
  }

  static getConfigForm() {
    const number = { entity: { filter: { domain: "number" } } };
    const labels = {
      entity: "Equalizer (choose any of its parameters)",
      manual: "Choose bands by hand",
      name: "Name",
      icon: "Icon",
      color: "Color",
      bands: "EQ bands",
      low_pass: "Low-pass (crossover) frequency",
      low_pass_slope: "Low-pass slope, only for drawing (dB/octave)",
      min_frequency: "Graph from (Hz)",
      max_frequency: "Graph to (Hz)",
    };
    return {
      schema: [
        { name: "entity", selector: { entity: { filter: { domain: "number", integration: "yamaha_dme" } } } },
        { name: "name", selector: { text: {} } },
        { name: "icon", selector: { icon: {} } },
        { name: "color", selector: { ui_color: {} } },
        { name: "low_pass_slope", selector: { number: { min: 6, max: 48, step: 6, mode: "box" } } },
        {
          type: "grid",
          name: "",
          schema: [
            { name: "min_frequency", selector: { number: { min: 10, max: 20000, mode: "box" } } },
            { name: "max_frequency", selector: { number: { min: 10, max: 20000, mode: "box" } } },
          ],
        },
        {
          type: "expandable",
          name: "manual",
          flatten: true,
          schema: [
            {
              name: "bands",
              selector: {
                object: {
                  multiple: true,
                  label_field: "frequency",
                  fields: {
                    frequency: { label: "Frequency", required: true, selector: number },
                    gain: { label: "Gain", selector: number },
                    q: { label: "Q", selector: number },
                  },
                },
              },
            },
            { name: "low_pass", selector: number },
          ],
        },
      ],
      computeLabel: (field) => labels[field.name],
    };
  }

  setConfig(config) {
    const bands = config.bands ?? [];
    if (!Array.isArray(bands) || bands.some((band) => !band?.frequency)) {
      throw new Error("Each EQ band needs a frequency entity");
    }
    if (!config.entity && !bands.length && !config.low_pass) throw new Error("Choose a parameter of the equalizer");
    if (config.min_frequency >= config.max_frequency) throw new Error("The graph must end above its start frequency");
    this._config = { icon: "mdi:equalizer", low_pass_slope: 24, min_frequency: 20, max_frequency: 20000, q_range: [63, 0.1], ...config };
    this._eq = undefined;
    this._findPoints();
  }

  set hass(hass) {
    const old = this._hass;
    this._hass = hass;
    // Called for every state change in Home Assistant: only react to the DME's own entities.
    const { entity } = this._config;
    if (entity && old?.entities !== hass.entities) {
      const device = hass.entities?.[entity]?.device_id;
      this._related = Object.keys(hass.entities ?? {}).filter(
        (id) => id.startsWith("number.") && hass.entities[id].device_id === device,
      );
    }
    const changed = (ids) => !old || ids.some((id) => old.states[id] !== hass.states[id]);
    if (entity && changed(this._related)) this._findPoints();
    if (changed(this._entities)) this._update();
  }

  /** Work out the points from the config; with `entity`, from all parameters of that EQ. */
  _findPoints() {
    const { entity, bands, low_pass: lowPass, name } = this._config;
    // Unavailable entities can't be looked up (they have no "parameter"): keep the last result.
    const offline = this._eq && this._entities.some((id) => this._hass?.states[id]?.state === "unavailable");
    const found = entity && !bands?.length && this._hass && !offline && findEq(this._hass, entity);
    const eq = found || this._eq || { bands: bands ?? (entity ? [{ frequency: entity }] : []) };
    if (this._eq && JSON.stringify(eq) === JSON.stringify(this._eq)) return;
    this._eq = eq;
    this._name = name ?? eq.name ?? "Equalizer";
    this._points = eq.bands.map((band, i) => ({ ...band, label: String(i + 1) }));
    const cutoff = lowPass ?? eq.lowPass;
    if (cutoff) this._points.push({ frequency: cutoff, label: "LP", lowPass: true });
    this._entities = [...new Set([entity, ...this._points.flatMap((p) => [p.frequency, p.gain, p.q])])].filter(Boolean);
    this._selected = 0;
    this._build();
    this._update();
  }

  connectedCallback() {
    this._resize ??= new ResizeObserver(([entry]) => {
      this._width = entry.contentRect.width;
      this._update();
    });
    if (this._graph) this._resize.observe(this._graph);
  }

  disconnectedCallback() {
    this._resize.disconnect();
  }

  getCardSize() {
    return 5;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  // ------------------------------------------------------------------ values

  /** Current value of an entity, or undefined while unavailable. */
  _value(entity) {
    if (this._pending.has(entity)) return this._pending.get(entity);
    const value = Number.parseFloat(this._hass?.states[entity]?.state);
    return Number.isNaN(value) ? undefined : value;
  }

  _limits(entity, fallback) {
    const { min, max } = this._hass?.states[entity]?.attributes ?? {};
    return min === undefined ? fallback : [min, max];
  }

  _q(point) {
    const position = this._value(point.q);
    return position === undefined ? undefined : positionToQ(position, ...this._limits(point.q), this._config.q_range);
  }

  /** Show the value at once and send it. While a call is running only the newest value is kept. */
  async _set(entity, value) {
    const [low, high] = this._limits(entity);
    value = clamp(value, low, high);
    if (value === this._value(entity)) return;
    this._pending.set(entity, value);
    this._update();
    if (this._sending.has(entity)) return;
    this._sending.add(entity);
    let sent;
    try {
      while (sent !== this._pending.get(entity)) {
        sent = this._pending.get(entity);
        await this._hass.callService("number", "set_value", { value: sent }, { entity_id: entity });
      }
      await new Promise((resolve) => setTimeout(resolve, ECHO_GRACE_MS));
    } catch {
      sent = this._pending.get(entity); // Home Assistant shows the error; fall back to the real value
    }
    this._sending.delete(entity);
    const newest = this._pending.get(entity);
    this._pending.delete(entity);
    if (newest === sent) this._update();
    else this._set(entity, newest);
  }

  // ---------------------------------------------------------------- geometry

  _scales() {
    const { min_frequency: from, max_frequency: to } = this._config;
    const right = this._width - PAD.right;
    const bottom = HEIGHT - PAD.bottom;
    const gains = this._points.filter((p) => p.gain).map((b) => this._limits(b.gain, NO_GAIN_RANGE));
    const low = Math.min(...(gains.length ? gains.map((g) => g[0]) : [NO_GAIN_RANGE[0]]));
    const high = Math.max(...(gains.length ? gains.map((g) => g[1]) : [NO_GAIN_RANGE[1]]));
    return {
      low,
      high,
      right,
      bottom,
      x: (f) => PAD.left + (Math.log(f / from) / Math.log(to / from)) * (right - PAD.left),
      y: (db) => PAD.top + ((high - db) / (high - low)) * (bottom - PAD.top),
      f: (x) => from * (to / from) ** ((x - PAD.left) / (right - PAD.left)),
      db: (y) => high - ((y - PAD.top) / (bottom - PAD.top)) * (high - low),
    };
  }

  /** Total gain of all bands and the low-pass at frequency f. */
  _totalDb(f) {
    let db = 0;
    for (const point of this._points) {
      const center = this._value(point.frequency);
      if (center === undefined) continue;
      if (point.lowPass) db += lowPassDb(f, center, this._config.low_pass_slope);
      else db += peakingDb(f, center, this._value(point.gain) ?? 0, this._q(point) ?? 1);
    }
    return db;
  }

  // --------------------------------------------------------------- rendering

  _build() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const { icon, color } = this._config;
    const accent = color
      ? /^[a-z-]+$/.test(color) ? `var(--${color}-color, ${color})` : escapeHtml(color)
      : "var(--state-media_player-active-color, var(--state-active-color, var(--primary-color)))";
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <ha-card style="--accent: ${accent}">
        <div class="header">
          <div class="icon"><ha-icon icon="${escapeHtml(icon)}"></ha-icon></div>
          <div class="text"><div class="name">${escapeHtml(this._name)}</div><div class="state"></div></div>
        </div>
        <svg class="graph" height="${HEIGHT}">
          <g class="grid"></g>
          <clipPath id="plot"><rect x="${PAD.left}" y="${PAD.top - 2}" width="100%" height="${HEIGHT - PAD.top - PAD.bottom + 4}"></rect></clipPath>
          <g clip-path="url(#plot)"><path class="area"></path><path class="curve"></path></g>
          ${this._points.map((p, i) => `
            <g class="point" data-index="${i}" tabindex="0" role="slider" aria-label="${p.lowPass ? "Low-pass" : `Band ${p.label}`}">
              <circle class="hit" r="22"></circle><circle class="dot" r="11"></circle>
              <text dy="3.5">${p.label}</text>
            </g>`).join("")}
        </svg>
        <div class="width" hidden>
          <div class="labels"><span>Q (higher is narrower)</span><span class="q"></span></div>
          <input type="range" step="1" aria-label="Q">
        </div>
      </ha-card>`;
    const find = (selector) => this.shadowRoot.querySelector(selector);
    this._graph = find(".graph");
    this._slider = find("input");
    this._slider.addEventListener("input", () => {
      const { q } = this._points[this._selected];
      this._set(q, this._mirrorQ(q, Number(this._slider.value)));
    });
    for (const element of this.shadowRoot.querySelectorAll(".point")) this._listen(element);
    if (this.isConnected) {
      this._resize.disconnect();
      this._resize.observe(this._graph);
    }
  }

  _listen(element) {
    const index = Number(element.dataset.index);
    const point = this._points[index];
    let grab; // offset between finger and point, so the point doesn't jump
    let start; // where the press began, until it becomes a drag
    const position = (event) => {
      const box = this._graph.getBoundingClientRect();
      return [event.clientX - box.left, event.clientY - box.top];
    };
    element.addEventListener("pointerdown", (event) => {
      this._select(index);
      if (event.button || this._value(point.frequency) === undefined) return;
      const [x, y] = position(event);
      grab = [x - this._pointX(point), y - this._pointY(point)];
      start = [x, y];
      element.setPointerCapture(event.pointerId);
    });
    element.addEventListener("pointermove", (event) => {
      if (!grab) return;
      const [x, y] = position(event);
      if (start && Math.hypot(x - start[0], y - start[1]) < 4) return; // a shaky click is not a drag
      start = undefined;
      const scales = this._scales();
      this._set(point.frequency, Math.round(scales.f(x - grab[0])));
      if (point.gain) this._set(point.gain, Math.round(scales.db(y - grab[1]) * 10) / 10);
    });
    for (const type of ["pointerup", "pointercancel"]) element.addEventListener(type, () => (grab = undefined));
    // Some Android browsers ignore touch-action on SVG and start scrolling the page mid-drag.
    element.addEventListener("touchmove", (event) => event.cancelable && event.preventDefault(), { passive: false });
    element.addEventListener("dblclick", () => {
      if (this._value(point.gain) !== undefined) this._set(point.gain, 0);
    });
    element.addEventListener("focus", () => this._select(index));
    element.addEventListener("wheel", (event) => {
      if (!point.q || this._value(point.q) === undefined) return;
      event.preventDefault();
      this._select(index);
      this._set(point.q, this._mirrorQ(point.q, this._mirrorQ(point.q, this._value(point.q)) - Math.sign(event.deltaY)));
    }, { passive: false });
    element.addEventListener("keydown", (event) => {
      const [dx, dy] = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[event.key] ?? [];
      if (dx === undefined) return;
      event.preventDefault();
      const frequency = this._value(point.frequency);
      if (dx && frequency !== undefined) {
        this._set(point.frequency, Math.round(frequency + dx * Math.max(1, frequency * 0.02)));
      }
      const gain = this._value(point.gain);
      if (dy && gain !== undefined) this._set(point.gain, Math.round((gain + dy * 0.5) * 10) / 10);
    });
  }

  /** Convert between a Q entity's position and the slider, where right is always a higher Q. */
  _mirrorQ(entity, position) {
    const [min, max] = this._limits(entity);
    const [first, last] = this._config.q_range;
    return first > last ? min + max - position : position;
  }

  _select(index) {
    this._selected = index;
    this._update();
  }

  _pointX(point) {
    const { x, right } = this._scales();
    return clamp(x(this._value(point.frequency) ?? 1000), PAD.left, right);
  }

  _pointY(point) {
    const { y, low, high } = this._scales();
    const db = point.lowPass ? lowPassDb(1, 1, this._config.low_pass_slope) : this._value(point.gain) ?? 0;
    return y(clamp(db, low, high));
  }

  _update() {
    if (!this._hass || !this._width) return;
    const scales = this._scales();
    const find = (selector) => this.shadowRoot.querySelector(selector);
    find(".grid").innerHTML = this._gridSvg(scales);

    let line = "";
    for (let x = PAD.left; x <= scales.right; x += 2) {
      const y = scales.y(this._totalDb(scales.f(x)));
      line += `${line ? "L" : "M"}${x} ${y.toFixed(1)}`;
    }
    const lastX = PAD.left + 2 * Math.floor((scales.right - PAD.left) / 2);
    const zero = scales.y(clamp(0, scales.low, scales.high));
    find(".curve").setAttribute("d", line);
    find(".area").setAttribute("d", `${line}L${lastX} ${zero}L${PAD.left} ${zero}Z`);

    this._points.forEach((point, i) => {
      const element = find(`.point[data-index="${i}"]`);
      element.setAttribute("transform", `translate(${this._pointX(point)} ${this._pointY(point)})`);
      element.setAttribute("aria-valuetext", this._describe(point));
      element.classList.toggle("selected", i === this._selected);
      element.classList.toggle("unavailable", this._value(point.frequency) === undefined);
    });

    const point = this._points[this._selected];
    const prefix = this._points.length > 1 ? `${point.lowPass ? "Low-pass" : `Band ${point.label}`} · ` : "";
    find(".state").textContent = prefix + this._describe(point);

    const q = this._q(point);
    find(".width").hidden = !this._points.some((p) => p.q);
    find(".width").classList.toggle("disabled", q === undefined);
    find(".q").textContent = q === undefined ? "" : this._format(q, q < 10 ? 2 : 1);
    this._slider.disabled = q === undefined;
    if (q !== undefined) {
      const [min, max] = this._limits(point.q);
      const value = this._mirrorQ(point.q, this._value(point.q));
      Object.assign(this._slider, { min, max, value });
      this._slider.style.setProperty("--position", (value - min) / (max - min));
    }
  }

  _gridSvg({ x, y, low, high, right, bottom }) {
    const step = [1, 2, 3, 6, 12, 24].find((s) => (high - low) / s <= 6) ?? 48;
    let svg = "";
    for (let db = Math.ceil(low / step) * step; db <= high; db += step) {
      svg += `<line class="${db === 0 ? "zero" : ""}" x1="${PAD.left}" x2="${right}" y1="${y(db)}" y2="${y(db)}"></line>`;
      svg += `<text x="${PAD.left - 6}" y="${y(db) + 3.5}" text-anchor="end">${db > 0 ? "+" : ""}${db}</text>`;
    }
    const { min_frequency: from, max_frequency: to } = this._config;
    for (const [f, label] of Object.entries(FREQ_TICKS).filter(([f]) => f >= from && f <= to)) {
      svg += `<line x1="${x(f)}" x2="${x(f)}" y1="${PAD.top}" y2="${bottom}"></line>`;
      const anchor = Number(f) === from ? "start" : Number(f) === to ? "end" : "middle";
      svg += `<text x="${x(f)}" y="${HEIGHT - 4}" text-anchor="${anchor}">${label}</text>`;
    }
    return svg;
  }

  _describe(point) {
    const frequency = this._value(point.frequency);
    if (frequency === undefined) return "Unavailable";
    const parts = [frequency < 1000 ? `${this._format(frequency, 0)} Hz` : `${this._format(frequency / 1000, 2)} kHz`];
    const gain = this._value(point.gain);
    if (gain !== undefined) parts.push(`${gain > 0 ? "+" : ""}${this._format(gain, 1)} dB`);
    return parts.join(" · ");
  }

  _format(value, digits) {
    return value.toLocaleString(this._hass.locale?.language, { maximumFractionDigits: digits });
  }
}

const STYLE = `
  ha-card { box-sizing: border-box; height: 100%; padding: 10px 12px 12px; display: flex; flex-direction: column; gap: 10px; }
  .header { display: flex; align-items: center; gap: 10px; }
  .icon { position: relative; display: flex; align-items: center; justify-content: center; width: 36px; height: 36px; color: var(--accent); flex: none; }
  .icon::before { content: ""; position: absolute; inset: 0; border-radius: var(--ha-tile-icon-border-radius, 50%); background: var(--accent); opacity: 0.2; }
  .icon ha-icon { position: relative; --mdc-icon-size: 24px; }
  .text { min-width: 0; color: var(--primary-text-color); }
  .text > div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; letter-spacing: 0.1px; }
  .name { font-size: 14px; font-weight: 500; line-height: 20px; }
  .state { font-size: 12px; line-height: 16px; letter-spacing: 0.4px; font-variant-numeric: tabular-nums; }
  svg { display: block; width: 100%; overflow: visible; user-select: none; -webkit-user-select: none; }
  .grid line { stroke: var(--divider-color); stroke-width: 1; opacity: 0.6; }
  .grid line.zero { stroke: var(--secondary-text-color); opacity: 0.6; }
  .grid text { fill: var(--secondary-text-color); font-size: 10px; }
  .curve { fill: none; stroke: var(--accent); stroke-width: 2.5; stroke-linejoin: round; }
  .area { fill: var(--accent); opacity: 0.2; }
  .point { cursor: grab; touch-action: none; outline: none; }
  .point:active { cursor: grabbing; }
  .hit { fill: transparent; }
  .dot { fill: var(--ha-card-background, var(--card-background-color, #fff)); stroke: var(--accent); stroke-width: 2.5; }
  .point text { fill: var(--primary-text-color); font-size: 10px; font-weight: 500; text-anchor: middle; pointer-events: none; }
  .selected .dot { fill: var(--accent); }
  .selected text { fill: var(--ha-card-background, var(--card-background-color, #fff)); }
  .point:focus-visible .dot { stroke: var(--primary-text-color); }
  .unavailable { opacity: 0.4; cursor: default; }
  .labels { display: flex; justify-content: space-between; margin-bottom: 4px; font-size: 12px; line-height: 16px; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
  .disabled { opacity: 0.4; }
  input {
    display: block; box-sizing: border-box; width: 100%; height: 42px; margin: 0; cursor: pointer; overflow: hidden;
    appearance: none; -webkit-appearance: none; touch-action: pan-y;
    border-radius: var(--ha-card-features-border-radius, 12px);
    --fill: calc(8px + var(--position, 0) * (100% - 16px) + 8px);
    background:
      linear-gradient(var(--accent), var(--accent)) 0 / var(--fill) 100% no-repeat,
      color-mix(in srgb, var(--accent) 20%, transparent);
  }
  input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  input::-webkit-slider-thumb { -webkit-appearance: none; width: 16px; height: 42px; background: linear-gradient(#fff, #fff) center / 4px 50% no-repeat; }
  input::-moz-range-thumb { width: 16px; height: 42px; border: none; border-radius: 0; background: linear-gradient(#fff, #fff) center / 4px 50% no-repeat; }
`;

/** After a reconnect (e.g. a restart), offer to refresh the page if this card was updated. */
async function checkForUpdate(connection) {
  const { version } = await connection.sendMessagePromise({ type: "manifest/get", integration: "yamaha_dme" });
  if (version === new URL(import.meta.url).searchParams.get("v")) return;
  const detail = {
    id: "frontend-update-available", // shared with Home Assistant's own message, so only one is shown
    message: `Yamaha DME was updated to ${version}. Refresh the page to use the new version.`,
    action: { text: "Refresh", primary: true, action: () => location.reload() },
    duration: -1,
    dismissable: true,
  };
  document.querySelector("home-assistant")?.dispatchEvent(new CustomEvent("hass-notification", { detail }));
}

if (!customElements.get("yamaha-dme-eq-card")) {
  window.hassConnection?.then(({ conn }) =>
    conn.addEventListener("ready", () => checkForUpdate(conn).catch(() => {})),
  ).catch(() => {});
  customElements.define("yamaha-dme-eq-card", YamahaDmeEqCard);
  (window.customCards ??= []).push({
    type: "yamaha-dme-eq-card",
    name: "Yamaha DME EQ",
    description: "Shape a DME equalizer by dragging points on its curve.",
    documentationURL: "https://github.com/greatmastix/Yamaha-DME-Homeassistant#eq-card",
  });
}
