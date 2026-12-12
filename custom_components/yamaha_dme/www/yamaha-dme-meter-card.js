/**
 * Yamaha DME meter card: live level meters with a peak mark for every channel.
 *
 * Plain JavaScript without a build step. The DME reports levels a few times per
 * second; the card fills in the movement between two readings. Levels are only
 * requested while the card is visible.
 */

// How long a bar glides, as a share of the time between two readings.
const RISE = 0.35;
const FALL = 0.9;
const MIN_FALL_MS = 250;
const PEAK_HOLD_MS = 1500;
const PEAK_FALL_DB_PER_S = 10;

const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const isMeter = (s) =>
  s?.entity_id.startsWith("sensor.") && s.attributes.parameter && s.attributes.unit_of_measurement === "dB";

/** One channel: turns occasional readings into smooth movement. All levels in dB. */
export class Ballistics {
  constructor(min) {
    Object.assign(this, { min, target: min, level: min, speed: 0, hold: min, peak: min, peakTime: 0, interval: 200 });
  }

  read(current, hold, now) {
    const interval = now - this.readTime;
    if (interval < 1000) this.interval += (interval - this.interval) * 0.2;
    this.readTime = now;
    this.target = Math.max(this.min, current);
    const highest = Math.max(this.min, current, hold);
    // Only a new hold value counts, as the DME may keep reporting the same one.
    if (highest >= this.peak && (hold > this.hold || current > this.peak)) {
      this.peak = highest;
      this.peakTime = now;
    }
    this.hold = Math.max(this.min, hold);
  }

  /** Move on by `ms`; returns false once nothing moves anymore. */
  step(ms, now) {
    const before = this.level;
    // A critically damped spring: speeds up and slows down gently, with hardly any overshoot.
    const rising = this.target > this.level;
    const glide = rising ? this.interval * RISE : Math.max(MIN_FALL_MS, this.interval * FALL);
    const omega = 2 / glide;
    const decay = Math.exp(-omega * ms);
    const distance = this.level - this.target;
    const push = (this.speed + omega * distance) * ms;
    this.speed = (this.speed - omega * push) * decay;
    this.level = Math.max(this.min, this.target + (distance + push) * decay);
    if (Math.abs(this.target - this.level) < 0.05 && Math.abs(this.speed) < 0.001) {
      this.level = this.target;
      this.speed = 0;
    }
    if (now - this.peakTime > PEAK_HOLD_MS) this.peak -= (PEAK_FALL_DB_PER_S * ms) / 1000;
    this.peak = Math.max(this.peak, this.level);
    return this.level !== before || this.peak > this.level;
  }
}

class YamahaDmeMeterCard extends HTMLElement {
  _subscriptions = [];
  _meters = new Map(); // entity -> { element, channels: [{ ballistics, bar, peak }] }
  _available = "";

  static getStubConfig(hass) {
    return { entities: Object.values(hass.states).filter(isMeter).slice(0, 4).map((s) => s.entity_id) };
  }

  static getConfigForm() {
    const labels = {
      entities: "Level meters",
      name: "Name",
      icon: "Icon",
      min: "Lowest level",
      interval: "Time between readings (longer if the DME can't keep up)",
    };
    return {
      schema: [
        {
          name: "entities",
          required: true,
          selector: { entity: { multiple: true, reorder: true, filter: { domain: "sensor", integration: "yamaha_dme" } } },
        },
        { name: "name", selector: { text: {} } },
        { name: "icon", selector: { icon: {} } },
        { name: "min", selector: { number: { min: -120, max: -20, step: 10, mode: "box", unit_of_measurement: "dB" } } },
        { name: "interval", selector: { number: { min: 50, max: 500, step: 10, mode: "box", unit_of_measurement: "ms" } } },
      ],
      computeLabel: (field) => labels[field.name],
    };
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  getCardSize() {
    return 1 + this._config.entities.length;
  }

  setConfig(config) {
    if (!Array.isArray(config.entities) || !config.entities.length) throw new Error("Choose at least one level meter");
    this._config = { name: "Levels", icon: "mdi:chart-bar", min: -60, interval: 100, ...config };
    this._build();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const states = this._config.entities.map((id) => hass.states[id]);
    // Becoming available again can mean that the integration was reloaded, which ends subscriptions.
    const available = states.map((s) => (s && s.state !== "unavailable" ? 1 : 0)).join("");
    if (!first && available === this._available) return;
    this._available = available;
    states.forEach((s, i) => {
      const { element } = this._meters.get(this._config.entities[i]);
      // "Component:Sub Pre" -> "Sub Pre"
      const name = s?.attributes.parameter?.split(":")[1] ?? s?.attributes.friendly_name ?? this._config.entities[i];
      element.querySelector(".label").textContent = name;
      element.classList.toggle("unavailable", available[i] === "0");
    });
    this._subscribe();
  }

  connectedCallback() {
    document.addEventListener("visibilitychange", this._subscribe);
    this._subscribe();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._subscribe);
    this._subscribe();
  }

  /** (Re)start the level streams; only stops them while the card can't be seen. */
  _subscribe = () => {
    for (const subscription of this._subscriptions) subscription.then((stop) => stop?.()).catch(() => {});
    this._subscriptions = [];
    for (const { channels } of this._meters.values()) {
      for (const { ballistics } of channels) ballistics.read(-Infinity, -Infinity, 0);
    }
    this._animate();
    if (!this._hass || !this.isConnected || document.hidden) return;
    const { entities, interval } = this._config;
    this._subscriptions = entities
      .filter((_, i) => this._available[i] === "1")
      .map((id) =>
        this._hass.connection
          .subscribeMessage((levels) => this._read(id, levels), {
            type: "yamaha_dme/subscribe_meter",
            entity_id: id,
            interval,
          })
          .catch((err) => console.warn(`Yamaha DME meter ${id}:`, err)),
      );
  };

  _read(id, { current, hold }) {
    const meter = this._meters.get(id);
    if (!meter) return;
    if (meter.channels.length !== current.length) this._addChannels(meter, current.length);
    const now = performance.now();
    // Levels are in 1/100 dB; 1 means "Over".
    meter.channels.forEach(({ ballistics }, i) => ballistics.read(current[i] / 100, (hold[i] ?? current[i]) / 100, now));
    this._animate();
  }

  _animate() {
    if (this._frame) return;
    this._lastFrame = performance.now();
    this._frame = requestAnimationFrame(this._draw);
  }

  _draw = () => {
    const now = performance.now();
    const elapsed = Math.min(100, now - this._lastFrame);
    this._lastFrame = now;
    const { min } = this._config;
    let moving = false;
    for (const { element, channels } of this._meters.values()) {
      let highest = min;
      for (const { ballistics, bar, peak } of channels) {
        moving = ballistics.step(elapsed, now) || moving;
        const position = (db) => Math.min(100, (1 - db / min) * 100);
        bar.style.clipPath = `inset(0 ${100 - position(ballistics.level)}% 0 0)`;
        peak.style.left = `${position(ballistics.peak)}%`;
        peak.hidden = ballistics.peak <= min;
        highest = Math.max(highest, ballistics.peak);
      }
      const value = element.querySelector(".value");
      const text = highest > 0 ? "Over" : highest <= min ? "–" : `${Math.round(highest)} dB`;
      if (value.textContent !== text) value.textContent = text;
      value.classList.toggle("over", highest > 0);
    }
    this._frame = moving && this.isConnected ? requestAnimationFrame(this._draw) : undefined;
  };

  _addChannels(meter, count) {
    const bars = meter.element.querySelector(".bars");
    bars.innerHTML = '<div class="channel"><div class="bar"></div><div class="peak" hidden></div></div>'.repeat(count);
    meter.channels = [...bars.children].map((channel) => ({
      ballistics: new Ballistics(this._config.min),
      bar: channel.querySelector(".bar"),
      peak: channel.querySelector(".peak"),
    }));
  }

  _build() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const { entities, name, icon, min } = this._config;
    const step = [6, 12, 20, 30].find((s) => -min / s <= 6) ?? 40;
    const ticks = [];
    for (let db = 0; db >= min; db -= step) {
      const position = (1 - db / min) * 100; // also shifts the label, so it never sticks out at the ends
      ticks.push(`<span style="left: ${position}%; transform: translateX(-${position}%)">${db}</span>`);
    }
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <ha-card style="--yellow: ${(1 + 12 / min) * 100}%; --red: ${(1 + 3 / min) * 100}%">
        <div class="header">
          <div class="icon"><ha-icon icon="${escapeHtml(icon)}"></ha-icon></div>
          <div class="name">${escapeHtml(name)}</div>
        </div>
        ${entities.map(() => `
          <div class="meter">
            <div class="labels"><span class="label"></span><span class="value">–</span></div>
            <div class="bars"></div>
          </div>`).join("")}
        <div class="scale">${ticks.join("")}</div>
      </ha-card>`;
    const elements = this.shadowRoot.querySelectorAll(".meter");
    this._meters = new Map(entities.map((id, i) => [id, { element: elements[i], channels: [] }]));
    for (const meter of this._meters.values()) this._addChannels(meter, 1);
    if (this._hass) {
      const hass = this._hass;
      this._hass = undefined;
      this.hass = hass; // fill in names for the new elements
    }
  }
}

const STYLE = `
  ha-card { --accent: var(--state-media_player-active-color, var(--state-active-color, var(--primary-color)));
    box-sizing: border-box; height: 100%; padding: 10px 12px 12px; display: flex; flex-direction: column; gap: 10px; }
  .header { display: flex; align-items: center; gap: 10px; }
  .icon { position: relative; display: flex; align-items: center; justify-content: center; width: 36px; height: 36px; color: var(--accent); flex: none; }
  .icon::before { content: ""; position: absolute; inset: 0; border-radius: var(--ha-tile-icon-border-radius, 50%); background: var(--accent); opacity: 0.2; }
  .icon ha-icon { position: relative; --mdc-icon-size: 24px; }
  .name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--primary-text-color); font-size: 14px; font-weight: 500; line-height: 20px; letter-spacing: 0.1px; }
  .labels { display: flex; justify-content: space-between; margin-bottom: 4px; font-size: 12px; line-height: 16px; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
  .over { color: var(--error-color, #db4437); font-weight: 500; }
  .unavailable { opacity: 0.4; }
  .bars { display: flex; flex-direction: column; gap: 3px; }
  .channel { position: relative; height: 10px; border-radius: 4px; overflow: hidden; background: color-mix(in srgb, var(--secondary-text-color) 20%, transparent); }
  .bar { position: absolute; inset: 0; clip-path: inset(0 100% 0 0);
    background: linear-gradient(to right, var(--success-color, #43a047) var(--yellow), var(--warning-color, #ffa600) var(--yellow) var(--red), var(--error-color, #db4437) var(--red)); }
  .peak { position: absolute; top: 0; bottom: 0; width: 2px; margin-left: -2px; background: var(--primary-text-color); }
  .scale { position: relative; height: 12px; margin-top: -6px; font-size: 10px; line-height: 12px; color: var(--secondary-text-color); }
  .scale span { position: absolute; }
`;

if (!customElements.get("yamaha-dme-meter-card")) {
  customElements.define("yamaha-dme-meter-card", YamahaDmeMeterCard);
  (window.customCards ??= []).push({
    type: "yamaha-dme-meter-card",
    name: "Yamaha DME level meters",
    description: "Live level meters with peak hold.",
    documentationURL: "https://github.com/greatmastix/Yamaha-DME-Homeassistant#level-meter-card",
  });
}
