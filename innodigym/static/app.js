// Draws whatever state the workout program sends. All decisions live in the program;
// the buttons here only send requests back. Nothing on this page can load the machine.

const token = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
const FINAL = new Set(["done", "stopped", "error"]);
const CALLOUT_REPS = 3; // by the third rep you know what kind of set it is
let state = {};
let frame = 0; // which of the two photos is showing
let fixing = false;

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

const capital = (text) => (text ? text[0].toUpperCase() + text.slice(1) : "");
const range = ([low, high]) => (low === high ? `${low}` : `${low}–${high}`);
const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, onClick, className) {
  const node = element("button", text, className);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function pictures() {
  const fromSet = state.set && state.set.pictures;
  return fromSet && fromSet.length ? fromSet : (state.exercise && state.exercise.pictures) || [];
}

function showPhoto() {
  const files = pictures();
  const photo = $("photo");
  photo.hidden = files.length === 0;
  if (!files.length) return;
  const file = files[frame % files.length];
  const src = `/pictures/${file}`;
  if (photo.getAttribute("src") !== src) photo.src = src;
  photo.alt = `${state.exercise ? state.exercise.name : "Exercise"}, position ${(frame % files.length) + 1} of ${files.length}`;
}

function renderHeader() {
  $("title").textContent = state.title || "Workout";
  document.title = state.title || "Workout";
  const badge = $("badge");
  badge.hidden = !(state.dry_run || state.test_kg);
  badge.textContent = state.dry_run ? "Dry run" : state.test_kg ? `Test run · ${state.test_kg} kg` : "";
  $("week").textContent = state.week ? `Week ${state.week}` : "";
  const exercise = state.exercise;
  $("position").textContent = exercise && state.phase !== "done" ? `Exercise ${exercise.index} of ${exercise.count}` : "";
  const progress = $("progress");
  progress.replaceChildren(...(state.exercises || []).map((item) => element("div", undefined, item.status)));
}

function renderScore() {
  const { phase, set } = state;
  const reps = state.reps || { count: 0, left: 0, right: 0, top: false };
  const logged = state.logged || [];
  const resting = phase === "rest" && state.rest;
  const big = $("big");

  $("score-label").textContent = resting ? "Rest" : "Reps";
  big.className = "big";
  if (resting) {
    big.textContent = clock(state.rest.remaining);
    big.classList.add("rest");
  } else {
    big.textContent = phase === "loaded" ? reps.count : 0;
    if (phase !== "loaded") big.classList.add("idle");
    else if (reps.top) big.classList.add("top");
  }

  let setText = "";
  if (set) {
    setText = `${resting ? "Next: set" : "Set"} ${set.number} of ${set.of}`;
    if (set.part) setText += ` · ${set.part}`;
    if (set.last && set.of > 1) setText += " · last set";
  }
  $("set-text").textContent = setText;

  // Shown from the moment the weight is set until the third rep.
  const callout = set && set.callout;
  const active = ["ready", "rest", "blocked", "loaded"].includes(phase);
  $("callout").hidden = !callout || !active || (phase === "loaded" && reps.count >= CALLOUT_REPS);
  if (callout) {
    $("callout-title").textContent = callout.title;
    $("callout-cue").textContent = callout.cue;
  }

  $("aim").hidden = !set || resting;
  if (set) {
    $("aim-range").textContent = range(set.target);
    $("aim-side").textContent = set.per_side
      ? phase === "loaded" ? `L ${reps.left} · R ${reps.right}` : "each side"
      : "";
  }

  // One cell per rep up to the top of the range; the target zone is outlined.
  const track = $("track");
  if (set) {
    const [low, high] = set.target;
    const last = logged[logged.length - 1];
    const filled = phase === "loaded" ? reps.count : resting && last ? last.reps : 0;
    track.className = `track${filled >= high ? " top" : ""}`;
    track.setAttribute("aria-label", `${plural(filled, "rep")}; the target is ${range(set.target)}`);
    track.replaceChildren(...Array.from({ length: high }, (_, i) =>
      element("div", undefined, i < filled ? "filled" : i >= low - 1 ? "zone" : "")));
  } else {
    track.replaceChildren();
  }

  const history = $("history");
  history.replaceChildren();
  const summary = state.summary || [];
  if (resting && logged.length) {
    const last = logged[logged.length - 1];
    history.append(element("strong", `Logged ${plural(last.reps, "rep")} at ${last.kg} kg`));
    const earlier = logged.slice(0, -1).map((row) => `Set ${row.set}: ${row.reps}`).join(" · ");
    history.append([capital(last.verdict), earlier].filter(Boolean).join(" · "));
  } else if (logged.length) {
    history.textContent = logged.map((row) => `Set ${row.set}${row.part ? ` ${row.part}` : ""}: ${plural(row.reps, "rep")} at ${row.kg} kg`).join(" · ");
  } else if (summary.length && phase !== "done") {
    const previous = summary[summary.length - 1];
    history.textContent = `${previous.exercise}. ${previous.lines.join(" ")}`;
  }

  $("rest-actions").hidden = !resting || fixing;
  $("fix-reps").hidden = !logged.length;
  $("fix-form").hidden = !fixing || !resting;
  if (!resting) fixing = false;
}

function renderDetail() {
  const { phase, set, exercise } = state;
  const waiting = phase === "ready" || phase === "rest";
  $("detail-label").hidden = phase !== "rest";
  if (exercise) {
    const match = exercise.name.match(/^(.*?)\s*\((.*)\)$/);
    const main = set && set.part ? set.part : match ? match[1] : exercise.name;
    const parts = [];
    if (set && set.part) parts.push("Superset");
    else if (match) parts.push(capital(match[2]));
    parts.push(`${exercise.sets} × ${exercise.reps_text}${exercise.per_side ? " each side" : ""}`);
    $("exercise").textContent = main;
    $("exercise-sub").textContent = parts.join(" · ");
  }
  $("kg").textContent = set ? set.kg : "–";
  $("steppers").hidden = !set || !waiting;

  const cue = $("cue-main");
  cue.className = "cue-main";
  if (!set) {
    cue.textContent = "";
    $("cue-sub").textContent = "";
  } else if (set.eccentric) {
    cue.textContent = `Eccentric: ${set.eccentric.up} kg up, ${set.eccentric.down} kg down`;
    cue.classList.add("eccentric");
    $("cue-sub").textContent = `Lower over about 3 seconds. ${capital(set.effort)}.`;
  } else {
    cue.textContent = set.slow ? "Lower over about 3 seconds" : capital(set.effort);
    const notes = [set.slow ? capital(set.effort) : "Not to failure"];
    if (exercise && exercise.note) notes.push(exercise.note);
    $("cue-sub").textContent = notes.join(" · ");
  }

  if (phase === "loaded") frame = (state.reps ? state.reps.count : 0) % 2; // flip with each rep
  showPhoto();
}

function renderFooter() {
  const { phase } = state;
  const top = state.reps && state.reps.top;
  const text = {
    starting: "Starting…",
    connecting: "Looking for the machine…",
    choose: "Choose a session.",
    ask: "Waiting for a weight.",
    ready: "Press the handle button to load when ready.",
    rest: "Resting. The handle button starts the next set.",
    loaded: top ? "Top of the range. Press the handle button to finish the set."
                : "Loaded. Press the handle button again when the set is done.",
    blocked: "The machine is loaded. Unload it with the handle button to continue.",
    done: "Session complete.",
  }[phase] || state.message || "";
  $("status").textContent = text;
  $("dot").className = `dot${phase === "loaded" ? " on" : ""}`;
  const active = ["ready", "rest", "loaded", "blocked"].includes(phase);
  $("sim-button").hidden = !(state.dry_run && active);
  $("skip-exercise").hidden = !(phase === "ready" || phase === "rest");
  $("end").hidden = FINAL.has(phase);
}

function renderOverlay() {
  const { phase, prompt } = state;
  const panel = $("panel");
  const nodes = [];
  if (phase === "choose" && prompt) {
    nodes.push(element("h2", state.title || "Today"), element("p", prompt.note));
    const row = element("div", undefined, "actions");
    if (prompt.missed) {
      nodes.push(element("p", `${prompt.options[prompt.missed]} hasn't been done this week.`, "sub"));
      row.append(button(`Do ${prompt.options[prompt.missed]} now`, () => send("choose", prompt.missed), "primary"));
    }
    for (const key of ["a", "b", "c"]) {
      if (key !== prompt.missed) row.append(button(prompt.options[key], () => send("choose", key)));
    }
    row.append(button("Not today", () => send(prompt.missed ? "quit" : "choose", "none")));
    nodes.push(row);
  } else if (phase === "ask" && prompt) {
    const form = element("form", undefined, "actions");
    const input = element("input");
    input.type = "number"; input.min = 2; input.max = 75; input.id = "answer"; input.required = true;
    const label = element("label", "kg"); label.htmlFor = "answer";
    const submit = element("button", "Set weight", "primary"); submit.type = "submit";
    form.append(input, label, submit);
    form.addEventListener("submit", (event) => { event.preventDefault(); send("answer", Number(input.value)); });
    nodes.push(element("h2", "Starting weight"), element("p", prompt.text.replace(/:$/, ".")), form);
  } else if (phase === "done") {
    nodes.push(element("h2", "Session complete"));
    const list = element("ul");
    for (const item of state.summary || []) {
      const row = element("li");
      row.append(element("strong", item.exercise), element("span", item.lines.join(" ")));
      list.append(row);
    }
    if (list.children.length) nodes.push(list);
    nodes.push(element("p", "Everything is saved. You can close this tab.", "sub"));
  } else if (phase === "stopped" || phase === "error") {
    nodes.push(element("h2", phase === "error" ? "Something went wrong" : "Stopped"), element("p", state.message || ""));
    nodes.push(element("p", "You can close this tab.", "sub"));
  } else if (!token) {
    nodes.push(element("h2", "Open from the terminal"), element("p", "Use the link that workout printed in the terminal."));
  }
  // Rebuilding the weight form on every update would wipe what is being typed.
  const key = `${phase}:${nodes.length}:${(state.summary || []).length}`;
  if (panel.dataset.key !== key || phase !== "ask") {
    panel.replaceChildren(...nodes);
    panel.dataset.key = key;
    if (phase === "ask") panel.querySelector("input").focus();
  }
  $("overlay").hidden = nodes.length === 0;
}

function render() {
  renderHeader();
  renderScore();
  renderDetail();
  renderFooter();
  renderOverlay();
}

// Controls
$("kg-down").addEventListener("click", () => state.set && send("weight", state.set.working_kg - 1));
$("kg-up").addEventListener("click", () => state.set && send("weight", state.set.working_kg + 1));
$("skip-rest").addEventListener("click", () => send("skip_rest"));
$("skip-exercise").addEventListener("click", () => send("skip_exercise"));
$("sim-button").addEventListener("click", () => send("button"));
$("fix-reps").addEventListener("click", () => {
  const logged = state.logged || [];
  fixing = true;
  $("fix-value").value = logged.length ? logged[logged.length - 1].reps : 0;
  render();
  $("fix-value").focus();
});
$("fix-cancel").addEventListener("click", () => { fixing = false; render(); });
$("fix-form").addEventListener("submit", (event) => {
  event.preventDefault();
  send("correct_reps", Number($("fix-value").value));
  fixing = false;
  render();
});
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
  endArmed = setTimeout(() => { end.textContent = "End session"; end.classList.remove("confirm"); endArmed = null; }, 3000);
});

// Between sets the photo alternates on its own; under load it follows the rep count.
setInterval(() => {
  if (state.phase !== "loaded") { frame += 1; showPhoto(); }
}, 1500);

addEventListener("resize", fit);
fit();
render();

if (token) {
  const events = new EventSource(`/events?t=${encodeURIComponent(token)}`);
  events.onmessage = (message) => {
    state = JSON.parse(message.data);
    for (const file of pictures()) new Image().src = `/pictures/${file}`; // warm both frames
    render();
    if (FINAL.has(state.phase)) events.close();
  };
  events.onerror = () => {
    if (!FINAL.has(state.phase)) $("status").textContent = "Lost contact with the workout program. Run workout again to pick up where you left off.";
  };
}
