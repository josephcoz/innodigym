// The guest's page. Draws whatever state the demo program sends; the buttons only send requests
// back. Nothing on this page can load the machine: that is the button on the handle.

const token = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
const FINAL = new Set(["stopped", "error"]);
const ONE = new Set(["demo_ready", "demo_loaded", "demo_blocked"]); // phases with one exercise up
const POUNDS = 2.2046;
let state = {};
let tick = 0; // drives the alternating photos
let built = false; // the gallery's cards are made once

function send(action, value) {
  fetch(`/command?t=${encodeURIComponent(token)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, value }),
  }).catch(() => {});
}

function fit() {
  const scale = Math.min(innerWidth / 1440, innerHeight / 900);
  const x = (innerWidth - 1440 * scale) / 2;
  const y = (innerHeight - 900 * scale) / 2;
  $("stage").style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const pounds = (kg) => Math.round(kg * POUNDS);

// What the number on the machine means in pounds: it is the weight on each cable.
function poundsText(exercise, kg) {
  if (exercise.equipment === "Long bar") return `${pounds(kg)} lb each side · ${pounds(kg) * 2} lb in all`;
  if (exercise.equipment === "Two handles") return `${pounds(kg)} lb each handle`;
  return `${pounds(kg)} lb`;
}

// One card per exercise, both photos stacked so swapping them never flashes. The long-bar
// exercises are one group and everything held by a handle the other, each under its own label.
function buildGallery() {
  const exercises = (state.demo && state.demo.exercises) || [];
  if (built || !exercises.length) return;
  built = true;
  const groups = new Map();
  exercises.forEach((exercise, index) => {
    const name = exercise.equipment === "Long bar" ? "Long bar" : "Handles";
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(card(exercise, index, name === "Long bar"));
  });
  $("gallery").replaceChildren(...[...groups].flatMap(([name, cards]) => {
    const grid = element("div", undefined, "cards");
    grid.append(...cards);
    return [element("div", name, "label"), grid];
  }));
  showCards();
}

function card(exercise, index, bar) {
  const card = element("button", undefined, "card");
  card.type = "button";
  const photos = element("div", undefined, "card-photos");
  exercise.pictures.forEach((file, frame) => {
    const photo = element("img");
    photo.src = `/pictures/${file}`;
    photo.alt = "";
    photo.dataset.frame = frame;
    photos.append(photo);
  });
  // Short enough for the card: "22 lb a side" under Long bar; "Two handles · 11 lb each", "One handle · 11 lb".
  const weight = `${pounds(exercise.kg)} lb${{ "Long bar": " a side", "Two handles": " each" }[exercise.equipment] || ""}`;
  const caption = element("div", undefined, "card-caption");
  caption.append(element("div", exercise.name, "card-name"),
    element("div", bar ? weight : `${exercise.equipment} · ${weight}`, "card-meta"));
  card.append(photos, caption);
  card.addEventListener("click", () => send("pick", index));
  return card;
}

// The cards swap photos one after another rather than all at once.
function showCards() {
  document.querySelectorAll(".card").forEach((card, index) => {
    const frame = Math.floor((tick + index) / 3) % 2;
    card.querySelectorAll("img").forEach((photo) => { photo.hidden = Number(photo.dataset.frame) !== frame; });
  });
}

// Under load the photo follows the cable; otherwise the two alternate, and the starting one is tagged.
function showPhoto() {
  const exercise = state.exercise;
  if (!exercise) return;
  const { pictures, poses } = exercise;
  let file = pictures[Math.floor(tick / 3) % pictures.length];
  if (state.phase === "demo_loaded") file = poses[(state.reps && state.reps.pose) || poses.start];
  const photo = $("photo");
  const src = `/pictures/${file}`;
  if (photo.getAttribute("src") !== src) photo.src = src;
  photo.alt = `${exercise.name}, position ${pictures.indexOf(file) + 1} of ${pictures.length}`;
  $("start-tag").hidden = state.phase === "demo_loaded" || file !== poses[poses.start];
}

function renderOne() {
  const { phase, exercise } = state;
  const loaded = phase === "demo_loaded";
  const big = $("big");
  big.className = `big${loaded ? "" : " idle"}`;
  big.textContent = loaded ? state.reps.count : state.last === null || state.last === undefined ? 0 : state.last;
  $("score-label").textContent = loaded || state.last === null || state.last === undefined ? "Reps" : "Last go";
  $("last").textContent = loaded ? "" : state.last ? `${plural(state.last, "rep")}. Go again, or pick another.` : "";
  $("equipment").textContent = exercise.equipment;
  $("exercise").textContent = exercise.name;
  $("exercise-sub").textContent = exercise.note || "";
  $("kg").textContent = exercise.kg;
  $("pounds").textContent = poundsText(exercise, exercise.kg);
  const waiting = phase === "demo_ready";
  $("steppers").hidden = !waiting;
  $("kg-down").disabled = exercise.kg <= 2;
  $("kg-up").disabled = exercise.kg >= state.demo.max_kg;
  showPhoto();
}

function render() {
  const { phase } = state;
  const one = ONE.has(phase) && state.exercise;
  $("title").textContent = state.title || "Try the machine";
  $("badge").hidden = !state.dry_run;
  $("where").textContent = phase === "gallery" ? "Pick one to try" : "";
  buildGallery();
  $("gallery").hidden = phase !== "gallery";
  $("one").hidden = !one;
  if (one) renderOne();

  const text = {
    starting: "Starting",
    connecting: "Looking for the machine",
    gallery: "Pick an exercise. The weight only comes on when you press the button on the handle.",
    demo_ready: "Press the button on the handle to turn the weight on.",
    demo_loaded: "Weight on. Press the button again when you are done.",
    demo_blocked: "The weight is on. Press the button on the handle to turn it off.",
  }[phase] || "";
  $("status").textContent = state.link && !FINAL.has(phase) ? "Lost the machine. Reconnecting…" : text;
  $("dots").hidden = phase !== "starting" && phase !== "connecting";
  $("dot").className = `dot${phase === "demo_loaded" ? " on" : ""}`;
  $("sim-button").hidden = !(state.dry_run && one);
  $("back").hidden = phase !== "demo_ready";
  $("end").hidden = phase !== "gallery";

  const nodes = [];
  if (FINAL.has(phase)) {
    nodes.push(element("h2", phase === "error" ? "Something went wrong" : "Demo ended"), element("p", state.message || ""),
      element("p", "You can close this tab.", "sub"));
  } else if (!token) {
    nodes.push(element("h2", "Open from the terminal"), element("p", "Use the link that workout demo printed in the terminal."));
  }
  $("panel").replaceChildren(...nodes);
  $("overlay").hidden = nodes.length === 0;
}

$("kg-down").addEventListener("click", () => state.exercise && send("weight", state.exercise.kg - 1));
$("kg-up").addEventListener("click", () => state.exercise && send("weight", state.exercise.kg + 1));
$("back").addEventListener("click", () => send("back"));
$("sim-button").addEventListener("click", () => send("button"));
let endArmed = null;
$("end").addEventListener("click", () => {
  const end = $("end");
  if (endArmed) {
    clearTimeout(endArmed);
    endArmed = null;
    send("quit");
    return;
  }
  end.textContent = "Tap again to end";
  end.classList.add("confirm");
  endArmed = setTimeout(() => { end.textContent = "End demo"; end.classList.remove("confirm"); endArmed = null; }, 3000);
});

setInterval(() => {
  tick += 1;
  showCards();
  if (state.phase !== "demo_loaded") showPhoto();
}, 500);

addEventListener("resize", fit);
fit();
render();

if (token) {
  const events = new EventSource(`/events?t=${encodeURIComponent(token)}`);
  events.onmessage = (message) => {
    state = JSON.parse(message.data);
    render();
    if (FINAL.has(state.phase)) events.close();
  };
  events.onerror = () => {
    if (FINAL.has(state.phase)) return;
    $("status").textContent = "Lost contact with the demo program. Run workout demo again.";
    $("dots").hidden = true;
  };
}
