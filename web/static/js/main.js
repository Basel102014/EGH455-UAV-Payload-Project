// main.js — UAVPayloadTAQ GCS dashboard client
// Real-time via Socket.IO (push, well under the REQ-M-19 4s budget) with an
// initial /api/latest fetch so a freshly opened tab isn't blank until the
// next event fires.

const MAX_CHART_POINTS = 60;

// ---- Nav / tabs ------------------------------------------------------
document.querySelectorAll(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-btn").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  });
});

// ---- Socket.IO connection --------------------------------------------
const socket = io();
const connIndicator = document.getElementById("connIndicator");

socket.on("connect", () => {
  connIndicator.textContent = "live";
  connIndicator.classList.add("online");
});
socket.on("disconnect", () => {
  connIndicator.textContent = "disconnected";
  connIndicator.classList.remove("online");
});

// ---- Charts ------------------------------------------------------------
const chartEnv = new Chart(document.getElementById("chartEnv"), {
  type: "line",
  data: {
    labels: [],
    datasets: [
      { label: "Temp (°C)", data: [], borderColor: "#35c2c1", tension: 0.3, yAxisID: "y" },
      { label: "Humidity (%)", data: [], borderColor: "#f2b134", tension: 0.3, yAxisID: "y" },
      { label: "Pressure (hPa)", data: [], borderColor: "#8ea0b3", tension: 0.3, yAxisID: "y1" },
      { label: "Light (lux)", data: [], borderColor: "#e0555a", tension: 0.3, yAxisID: "y" },
    ],
  },
  options: {
    responsive: true,
    animation: false,
    scales: {
      y: { position: "left", ticks: { color: "#8ea0b3" } },
      y1: { position: "right", ticks: { color: "#8ea0b3" }, grid: { drawOnChartArea: false } },
      x: { ticks: { color: "#8ea0b3", maxTicksLimit: 8 } },
    },
    plugins: { legend: { labels: { color: "#e7edf3" } } },
  },
});

const chartGas = new Chart(document.getElementById("chartGas"), {
  type: "line",
  data: { labels: [], datasets: [] },
  options: {
    responsive: true,
    animation: false,
    scales: {
      y: { ticks: { color: "#8ea0b3" } },
      x: { ticks: { color: "#8ea0b3", maxTicksLimit: 8 } },
    },
    plugins: { legend: { labels: { color: "#e7edf3" } } },
  },
});
const gasDatasetIndex = {};
const gasColors = ["#35c2c1", "#f2b134", "#e0555a", "#8ea0b3", "#7fd858", "#c084fc"];

function pushPoint(chart, label, values) {
  chart.data.labels.push(label);
  if (chart.data.labels.length > MAX_CHART_POINTS) chart.data.labels.shift();
  chart.data.datasets.forEach((ds, i) => {
    ds.data.push(values[i]);
    if (ds.data.length > MAX_CHART_POINTS) ds.data.shift();
  });
  chart.update("none");
}

function updateGasChart(gas, label) {
  Object.keys(gas).forEach(key => {
    if (!(key in gasDatasetIndex)) {
      const idx = chartGas.data.datasets.length;
      gasDatasetIndex[key] = idx;
      chartGas.data.datasets.push({
        label: key, data: [], borderColor: gasColors[idx % gasColors.length], tension: 0.3,
      });
    }
  });
  chartGas.data.labels.push(label);
  if (chartGas.data.labels.length > MAX_CHART_POINTS) chartGas.data.labels.shift();
  chartGas.data.datasets.forEach(ds => {
    ds.data.push(gas[ds.label] ?? null);
    if (ds.data.length > MAX_CHART_POINTS) ds.data.shift();
  });
  chartGas.update("none");
}

// ---- Sensor updates ------------------------------------------------------
function renderSensors(s) {
  if (s.temperature == null && s.pressure == null) return;
  document.getElementById("g-temp").textContent = fmt(s.temperature);
  document.getElementById("g-pressure").textContent = fmt(s.pressure);
  document.getElementById("g-humidity").textContent = fmt(s.humidity);
  document.getElementById("g-light").textContent = fmt(s.light);
  document.getElementById("sensorsUpdated").textContent = "last update: " + tsToLocal(s.timestamp);

  const gasGrid = document.getElementById("gasGrid");
  const gasKeys = Object.keys(s.gas || {});
  const gs = s.gas_status;
  if (gs && gs.state !== "ready") {
    // Estimates need a warm-up + baseline capture first; say so instead of showing blanks.
    gasGrid.innerHTML = `<span class="gas-pill">${gasStatusText(gs)}</span>`;
  } else if (gasKeys.length) {
    gasGrid.innerHTML = gasKeys.map(k => {
      const v = s.gas[k];
      const why = gs && gs.channels ? gs.channels[k] : null;
      const val = (v == null) ? `<b>${why || "—"}</b>` : `<b>${fmtPpm(v)} ppm</b>`;
      return `<span class="gas-pill">${k}: ${val}</span>`;
    }).join("");
  }

  const label = new Date((s.timestamp || Date.now() / 1000) * 1000).toLocaleTimeString();
  pushPoint(chartEnv, label, [s.temperature, s.humidity, s.pressure, s.light]);
  updateGasChart(s.gas || {}, label);
}

function fmtPpm(v) { return v < 0.1 ? v.toFixed(3) : v.toFixed(2); }

function gasStatusText(gs) {
  if (gs.state === "warming up") return `Gas sensor warming up (${Math.ceil(gs.warmup_remaining_s || 0)} s left)`;
  if (gs.state === "capturing R0") return `Gas baseline: ${gs.baseline_samples}/${gs.baseline_samples_required}`;
  return `Gas estimates: ${gs.state || "unavailable"}`;
}

function fmt(v) { return (v === null || v === undefined) ? "—" : (typeof v === "number" ? v.toFixed(1) : v); }
function tsToLocal(ts) { return ts ? new Date(ts * 1000).toLocaleTimeString() : "—"; }

// ---- Detections ------------------------------------------------------
function renderDetection(target, data) {
  const time = tsToLocal(data.timestamp);
  if (target === "valve") {
    document.getElementById("t-valve").textContent = data.state ?? "—";
    document.getElementById("t-valve-time").textContent = time;
    document.getElementById("d-valve-state").textContent = (data.state ?? "—").toUpperCase();
    document.getElementById("d-valve-conf").textContent = "confidence: " + fmt(data.confidence);
  } else if (target === "gauge") {
    const reading = `${fmt(data.value)} ${data.unit ?? ""}`;
    document.getElementById("t-gauge").textContent = reading;
    document.getElementById("t-gauge-time").textContent = time;
    document.getElementById("d-gauge-value").textContent = reading;
    document.getElementById("d-gauge-unit").textContent = "unit: " + (data.unit ?? "—");
  } else if (target === "aruco") {
    const label = `ID ${data.marker_id}`;
    document.getElementById("t-aruco").textContent = label;
    document.getElementById("t-aruco-time").textContent = time;
    document.getElementById("d-aruco-id").textContent = label;
    document.getElementById("d-aruco-xyz").textContent =
      `x: ${fmt(data.x)}, y: ${fmt(data.y)}, z: ${fmt(data.z)}`;
  }
  speakDetection(target, data);
}

function speakDetection(target, data) {
  if (!document.getElementById("voiceToggle").checked) return;
  if (!("speechSynthesis" in window)) return;
  let text = "";
  if (target === "valve") text = `Valve detected. ${data.state}.`;
  else if (target === "gauge") text = data.value == null ? "Pressure gauge detected." : `Pressure gauge detected. Reading ${data.value} ${data.unit || ""}.`;
  else if (target === "aruco") text = `ArUCO marker ${data.marker_id} detected.`;
  if (!text) return;
  const utt = new SpeechSynthesisUtterance(text);
  utt.rate = 1.0;
  window.speechSynthesis.speak(utt);
}

// ---- Video frame ------------------------------------------------------
function renderFrame(image_b64) {
  const src = "data:image/jpeg;base64," + image_b64;
  [document.getElementById("liveFrame"), document.getElementById("liveFrame2")].forEach(img => {
    if (!img) return;
    img.src = src;
    img.style.display = "block";
  });
  const ph = document.getElementById("videoPlaceholder");
  if (ph) ph.style.display = "none";
  const fu = document.getElementById("frameUpdated");
  if (fu) fu.textContent = "last frame: " + new Date().toLocaleTimeString();
}

// ---- Socket event wiring ------------------------------------------------
socket.on("sensor_update", renderSensors);
socket.on("detection_update", (msg) => renderDetection(msg.target, msg.data));
socket.on("frame_update", (msg) => renderFrame(msg.image_b64));
socket.on("lcd_mode_update", (msg) => setLcdActive(msg.mode));

// ---- Initial state fetch (covers the moment before the socket connects) --
fetch("/api/latest").then(r => r.json()).then(state => {
  renderSensors(state.sensors);
  Object.entries(state.detections).forEach(([target, data]) => { if (data) renderDetection(target, data); });
  setLcdActive(state.lcd_mode);
});

// ---- Logs tab ------------------------------------------------------------
document.getElementById("logForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const type = document.getElementById("logType").value;
  const startEl = document.getElementById("logStart").value;
  const endEl = document.getElementById("logEnd").value;
  const start = startEl ? new Date(startEl).getTime() / 1000 : 0;
  const end = endEl ? new Date(endEl).getTime() / 1000 : Date.now() / 1000;

  const res = await fetch(`/api/logs/${type}?start=${start}&end=${end}`);
  const rows = await res.json();
  renderLogTable(type, rows);
});

function renderLogTable(type, rows) {
  const table = document.getElementById("logTable");
  const thead = table.querySelector("thead");
  const tbody = table.querySelector("tbody");
  tbody.innerHTML = "";
  if (!rows.length) {
    thead.innerHTML = "<tr><th>No results</th></tr>";
    return;
  }
  let cols;
  if (type === "sensors") cols = ["timestamp", "temperature", "pressure", "humidity", "light", "gas"];
  else if (type === "detections") cols = ["timestamp", "target_type", "payload"];
  else cols = ["timestamp", "level", "message"];

  thead.innerHTML = "<tr>" + cols.map(c => `<th>${c}</th>`).join("") + "</tr>";
  rows.forEach(r => {
    const tr = document.createElement("tr");
    tr.innerHTML = cols.map(c => {
      let v = r[c];
      if (c === "timestamp") v = tsToLocal(v);
      if (typeof v === "object") v = JSON.stringify(v);
      return `<td>${v ?? "—"}</td>`;
    }).join("");
    tbody.appendChild(tr);
  });
}

// ---- Payload controls / LCD ------------------------------------------
document.querySelectorAll(".lcd-btn").forEach(btn => {
  btn.addEventListener("click", async () => {
    const mode = btn.dataset.mode;
    await fetch("/api/lcd", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    setLcdActive(mode);
  });
});

function setLcdActive(mode) {
  document.querySelectorAll(".lcd-btn").forEach(b => b.classList.toggle("active", b.dataset.mode === mode));
  document.getElementById("lcdCurrentMode").textContent = mode ?? "—";
}

// ---- Uptime poll (cheap, every 10s; not on the critical <4s data path) --
setInterval(() => {
  fetch("/api/uptime").then(r => r.json()).then(d => {
    document.getElementById("uptimeSeconds").textContent = Math.round(d.logged_seconds) + "s";
  }).catch(() => {});
}, 10000);
