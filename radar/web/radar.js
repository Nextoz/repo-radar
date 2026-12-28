// Progressive enhancement only: every page is complete without this file.
// Repository text is untrusted, so it is only ever written with textContent.
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const node = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });

function theme() {
  const button = $("#theme");
  if (!button) return;
  const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
  const name = () => button.setAttribute("aria-label", dark() ? "Use the light theme" : "Use the dark theme");
  button.addEventListener("click", () => {
    const next = dark() ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("pref-theme", next); } catch { /* the choice lasts for this page */ }
    name();
  });
  name();
}

function scope() {
  const svg = $("#scope"), out = $("#scope-out");
  if (!svg || !out) return;
  const spokes = $$(".sp", svg), arm = $("#arm", svg);
  let current = -1;
  function show(index) {
    index = (index + spokes.length) % spokes.length;
    if (index === current) return;
    spokes[current]?.classList.remove("on");
    current = index;
    const spoke = spokes[index], { a, n, v, t, h } = spoke.dataset;
    spoke.classList.add("on");
    svg.classList.add("dim");
    const x = Math.sin(a), y = -Math.cos(a);
    for (const [key, value] of [["x1", x * 80], ["y1", y * 80], ["x2", x * 268], ["y2", y * 268]]) arm.setAttribute(key, value.toFixed(1));
    const title = node(h ? "a" : "strong", n);
    if (h) title.href = h;
    out.replaceChildren(title, node("b", v), node("span", t));
  }
  function aim(event) {
    const box = svg.getBoundingClientRect();
    const x = event.clientX - box.left - box.width / 2, y = event.clientY - box.top - box.height / 2;
    if (Math.hypot(x, y) < box.width * 0.1) return;
    let angle = Math.atan2(x, -y);
    if (angle < 0) angle += 2 * Math.PI;
    let best = 0;
    spokes.forEach((spoke, index) => {
      if (Math.abs(spoke.dataset.a - angle) < Math.abs(spokes[best].dataset.a - angle)) best = index;
    });
    show(best);
  }
  svg.addEventListener("pointermove", (event) => { if (event.pointerType === "mouse") aim(event); });
  svg.addEventListener("click", aim); // a completed tap, so scrolling past never selects
  $("#scope-prev").addEventListener("click", () => show(current < 0 ? -1 : current - 1));
  $("#scope-next").addEventListener("click", () => show(current + 1));
}

function breakoutMap() {
  const stage = $("#map");
  if (!stage) return;
  const tip = $("#map-tip"), slider = $("#map-day"), when = $("#map-when"), replay = $("#map-replay"), bars = $$("#map-hist i");
  const days = JSON.parse(slider.dataset.days);
  let points = null, loading = null, timer = 0, picked = -1;
  const load = () => (loading ??= fetch(stage.dataset.src).then((reply) => reply.json()).then((data) => { points = data.points; }).catch(() => { points = []; }));

  function day(index) {
    slider.value = index;
    const [chosen] = days[index];
    for (const group of $$(".day, .note", stage)) {
      group.classList.toggle("off", group.dataset.d > chosen);
      group.classList.toggle("now", group.dataset.d === chosen);
    }
    bars.forEach((bar, at) => bar.classList.toggle("sel", at === index));
    const total = days.slice(0, index + 1).reduce((sum, item) => sum + item[1], 0);
    const label = new Date(chosen + "T00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
    when.replaceChildren(node("b", label), document.createTextNode(`${days[index][1].toLocaleString("en")} new, ${total.toLocaleString("en")} total`));
    slider.setAttribute("aria-valuetext", when.textContent);
    $("#map-now").textContent = `flagged ${label}`;
    hide();
  }
  function hide() {
    tip.hidden = true;
    picked = -1;
    $$(".pick", stage).forEach((ring) => { ring.setAttribute("cx", -20); });
  }
  function pick(index, svg) {
    const point = points[index], phone = svg.classList.contains("phone");
    const [name, gain, pace, stars, date, kind, burst] = point, [x, y] = phone ? point.slice(9, 11) : point.slice(7, 9);
    picked = index;
    const ring = $(".pick", svg);
    ring.setAttribute("cx", x);
    ring.setAttribute("cy", y);
    const outcome = { early: "Radar was ahead of Trending", late: "Trending had it first", ambiguous: "Too close to call", unclassifiable: "On Trending, timing unknown", pending: "Not seen on Trending so far" }[kind];
    const usual = pace < -1 ? `was losing ${Math.round(-pace)} a day` : pace < 1 ? "was flat before" : `usually ${Math.round(pace)} a day`;
    tip.replaceChildren(node("b", name), node("span", `+${gain.toLocaleString("en")} stars a day, ${usual}`), node("span", `${stars.toLocaleString("en")} stars when flagged, ${date}`), node("span", burst ? "One of the look-alikes from a single run" : outcome));
    tip.hidden = false;
    const box = svg.getBoundingClientRect(), view = svg.viewBox.baseVal;
    const left = x / view.width * box.width, top = y / view.height * box.height;
    tip.style.left = `${Math.max(0, Math.min(box.width - tip.offsetWidth, left > box.width / 2 ? left - tip.offsetWidth - 14 : left + 14))}px`;
    tip.style.top = `${Math.max(0, Math.min(box.height - tip.offsetHeight, top - tip.offsetHeight / 2))}px`;
  }
  async function aim(event) {
    const svg = event.currentTarget, { clientX, clientY } = event;
    await load();
    if (event.pointerType === "mouse" && !svg.matches(":hover")) return; // left while the data was loading
    const box = svg.getBoundingClientRect(), view = svg.viewBox.baseVal, at = svg.classList.contains("phone") ? 9 : 7, last = days[slider.value][0];
    const x = (clientX - box.left) / box.width * view.width, y = (clientY - box.top) / box.height * view.height;
    let best = -1, reach = 26;
    points.forEach((point, index) => {
      const distance = Math.hypot(point[at] - x, point[at + 1] - y);
      if (point[4] <= last && distance < reach) { best = index; reach = distance; }
    });
    if (best < 0) hide(); else if (best !== picked) pick(best, svg);
  }
  for (const svg of $$("svg.map", stage)) {
    svg.addEventListener("pointermove", aim);
    svg.addEventListener("pointerdown", aim);
    svg.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse") hide(); });
  }
  const stop = () => { clearInterval(timer); timer = 0; replay.textContent = "Replay"; };
  slider.addEventListener("input", () => { stop(); day(+slider.value); });
  replay.addEventListener("click", () => {
    if (timer) return stop();
    let index = 0;
    day(0);
    replay.textContent = "Stop";
    timer = setInterval(() => { if (++index >= days.length) stop(); else day(index); }, calm.matches ? 1200 : 550);
  });
}

function filters() {
  const box = $("#filter");
  if (!box) return;
  const words = $("input", box), language = $("select", box), count = $("output", box), rows = $$("[data-find]"), folds = $$("details[data-fold]");
  const total = new Set(rows.map((row) => row.dataset.find)).size;
  const wasOpen = folds.map((fold) => fold.open);
  function apply() {
    const query = words.value.trim().toLowerCase(), chosen = language?.value || "", active = Boolean(query || chosen);
    const found = new Set(); // a repository can also appear in the interests group
    for (const row of rows) {
      const match = row.dataset.find.includes(query) && (!chosen || row.dataset.lang === chosen);
      row.hidden = !match;
      if (match) found.add(row.dataset.find);
    }
    document.body.classList.toggle("filtering", active);
    folds.forEach((fold, index) => { fold.open = active || wasOpen[index]; });
    for (const group of $$("[data-group]")) group.hidden = active && !$("[data-find]:not([hidden])", group);
    count.textContent = active ? `${found.size.toLocaleString("en")} of ${total.toLocaleString("en")} match` : "";
  }
  words.addEventListener("input", apply);
  language?.addEventListener("change", apply);
  box.addEventListener("submit", (event) => event.preventDefault());
  apply();
}

function history() {
  for (const plot of $$(".plot[data-p]")) {
    const points = plot.dataset.p.split(";").map((item) => item.split(","));
    const line = node("i", ""), tip = node("div", "");
    line.className = "cross";
    tip.className = "ptip";
    line.hidden = tip.hidden = true;
    plot.append(line, tip);
    plot.addEventListener("pointermove", (event) => {
      const box = plot.getBoundingClientRect(), x = (event.clientX - box.left) / box.width * 100;
      const [px, , stars, when] = points.reduce((best, point) => (Math.abs(point[0] - x) < Math.abs(best[0] - x) ? point : best));
      line.hidden = tip.hidden = false;
      line.style.left = `${px}%`;
      tip.replaceChildren(node("b", `${Number(stars).toLocaleString("en")} stars`), node("span", `${when} UTC`));
      tip.style.left = `${px}%`;
      tip.classList.toggle("flip", px > 60);
    });
    plot.addEventListener("pointerleave", () => { line.hidden = tip.hidden = true; });
  }
}

theme();
scope();
breakoutMap();
filters();
history();
