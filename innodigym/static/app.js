// Draws whatever state the workout program sends. All decisions live in the program;
// the buttons here only send requests back. Nothing on this page can load the machine.

const token = new URLSearchParams(location.search).get("t") || "";
const $ = (id) => document.getElementById(id);
const FINAL = new Set(["done", "stopped", "error"]);
const CALLOUT_REPS = 3; // by the third rep you know what kind of set it is
let state = {};
let frame = 0; // which of the two photos is showing between sets
let fixing = false;
let audio = null;
let clip = null; // today's "great job", spoken
let clipFile = null;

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

// A short tone when a timed round ends. Browsers only allow sound after a click on the page.
addEventListener("pointerdown", () => {
  if (!audio && window.AudioContext) audio = new AudioContext();
}, { once: true });

// The spoken phrase is fetched as soon as the program says which one it will be and kept in memory:
// by the time it is shown, the program is seconds from stopping and there is nothing left to fetch from.
function loadClip() {
  const file = state.praise && state.praise.audio && state.praise.audio.file;
  if (!file || file === clipFile) return;
  clipFile = file;
  fetch(`/sounds/${file}`)
    .then((reply) => (reply.ok ? reply.blob() : Promise.reject()))
    .then((blob) => { clip = new Audio(URL.createObjectURL(blob)); render(); })
    .catch(() => { clipFile = null; });
}

function speaker() {
  const node = button("", () => { clip.currentTime = 0; clip.play().catch(() => {}); }, "speaker");
  node.setAttribute("aria-label", "Hear it said");
  node.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h4l5 4V5L8 9H4z" fill="currentColor"/>'
    + '<path d="M16 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
  return node;
}

function beep() {
  if (!audio) return;
  const tone = audio.createOscillator();
  const volume = audio.createGain();
  tone.frequency.value = 880;
  volume.gain.setValueAtTime(0.25, audio.currentTime);
  volume.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.6);
  tone.connect(volume).connect(audio.destination);
  tone.start();
  tone.stop(audio.currentTime + 0.6);
}

// Confetti for a finished session: one burst, drawn over the page, then gone.
function confetti() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const canvas = $("confetti");
  const ink = canvas.getContext("2d");
  const colors = ["#f4a93a", "#f2f4f6", "#5fb8a8", "#e2647a", "#7aa7e8"];
  const random = (low, high) => low + Math.random() * (high - low);
  const pieces = Array.from({ length: 140 }, (_, i) => ({
    x: random(0, 1440), y: random(-420, -20), wide: random(8, 16), tall: random(5, 11),
    drift: random(-60, 60), fall: random(200, 420), spin: random(-5, 5), angle: random(0, Math.PI),
    sway: random(0, Math.PI * 2), color: colors[i % colors.length],
  }));
  canvas.hidden = false;
  ink.setTransform(2, 0, 0, 2, 0, 0); // drawn at twice the stage's 1440 × 900 so it stays crisp
  let last = performance.now();
  function draw(now) {
    const step = Math.min((now - last) / 1000, 0.05);
    last = now;
    ink.clearRect(0, 0, 1440, 900);
    let falling = false;
    for (const piece of pieces) {
      piece.sway += step * 3;
      piece.x += (piece.drift + Math.sin(piece.sway) * 60) * step;
      piece.y += piece.fall * step;
      piece.angle += piece.spin * step;
      if (piece.y < 920) falling = true;
      ink.save();
      ink.translate(piece.x, piece.y);
      ink.rotate(piece.angle);
      ink.fillStyle = piece.color;
      ink.fillRect(-piece.wide / 2, -piece.tall / 2, piece.wide, piece.tall * Math.abs(Math.cos(piece.sway)) + 1); // flutter
      ink.restore();
    }
    if (falling) requestAnimationFrame(draw);
    else canvas.hidden = true;
  }
  requestAnimationFrame(draw);
}

function pictures() {
  const fromSet = state.set && state.set.pictures;
  return fromSet && fromSet.length ? fromSet : (state.exercise && state.exercise.pictures) || [];
}

// Under load the photo follows the cable; between sets the two photos alternate, and the one
// showing where the exercise starts is tagged.
function showPhoto() {
  const files = pictures();
  const poses = state.set && state.set.poses;
  $("photo-wrap").hidden = files.length === 0;
  if (!files.length) return;
  let file = files[frame % files.length];
  let tagged = false;
  if (poses && state.phase === "loaded") {
    file = poses[(state.reps && state.reps.pose) || poses.start];
  } else if (poses) {
    tagged = file === poses[poses.start] && ["ready", "rest", "blocked", "paused"].includes(state.phase);
  }
  const photo = $("photo");
  const src = `/pictures/${file}`;
  if (photo.getAttribute("src") !== src) photo.src = src;
  photo.alt = `${state.exercise ? state.exercise.name : "Exercise"}, position ${files.indexOf(file) + 1} of ${files.length}`;
  $("start-tag").hidden = !tagged;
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
  const timed = Boolean(set && set.timed);
  const resting = phase === "rest" && state.rest;
  const running = phase === "timed" && state.timer;
  const paused = phase === "paused"; // unloaded short of the range: the count stays up
  const counting = phase === "loaded" || paused;
  const big = $("big");

  $("score-label").textContent = resting ? "Rest" : timed ? (running ? "Time" : "Round") : paused ? "Paused" : "Reps";
  big.className = "big";
  if (resting) {
    big.textContent = clock(state.rest.remaining);
    big.classList.add("rest");
  } else if (timed) {
    big.textContent = clock(state.timer ? state.timer.remaining : set.seconds);
    big.classList.add("rest");
    if (!running) big.classList.add("idle");
  } else {
    big.textContent = counting ? reps.count : 0;
    if (!counting) big.classList.add("idle");
    else if (paused) big.classList.add("paused");
    else if (reps.top) big.classList.add("top");
  }

  let setText = "";
  if (set) {
    const word = timed ? "round" : "set";
    setText = `${resting ? `Next: ${word}` : capital(word)} ${set.number} of ${set.of}`;
    if (set.part) setText += ` · ${set.part}`;
    if (set.last && set.of > 1) setText += ` · last ${word}`;
  }
  $("set-text").textContent = setText;

  // Shown from the moment the weight is set until the third rep.
  const callout = set && set.callout;
  const active = ["ready", "rest", "blocked", "loaded", "paused"].includes(phase);
  $("callout").hidden = !callout || !active || (counting && reps.count >= CALLOUT_REPS);
  if (callout) {
    $("callout-title").textContent = callout.title;
    $("callout-cue").textContent = callout.cue;
  }

  // A machine set aims for a rep range; a timed round shows last session's count to beat.
  const beat = timed && set.beat !== null && set.beat !== undefined;
  $("aim").hidden = !set || resting || (timed && !beat);
  if (set && !timed) {
    $("aim-word").textContent = "aim for";
    $("aim-range").textContent = range(set.target);
    $("aim-side").textContent = set.per_side
      ? counting ? `L ${reps.left} · R ${reps.right}` : "each side"
      : "";
  } else if (beat) {
    $("aim-word").textContent = "last time";
    $("aim-range").textContent = set.beat;
    $("aim-side").textContent = "reps";
  }

  // One cell per rep up to the top of the range; the target zone is outlined.
  const track = $("track");
  if (set && set.target) {
    const [low, high] = set.target;
    const last = logged[logged.length - 1];
    const filled = counting ? reps.count : resting && last ? last.reps : 0;
    track.className = `track${filled >= high ? " top" : ""}`;
    track.setAttribute("aria-label", `${plural(filled, "rep")}; the target is ${range(set.target)}`);
    track.replaceChildren(...Array.from({ length: high }, (_, i) =>
      element("div", undefined, i < filled ? "filled" : i >= low - 1 ? "zone" : "")));
  } else {
    track.replaceChildren();
    track.removeAttribute("aria-label");
  }

  // A set closed with End set here reads "skipped" at no reps, "ended early" otherwise.
  const skipped = (row) => Boolean(row.ended_early) && row.reps === 0;
  const describe = (row) => {
    if (row.kg === null) return `Round ${row.set}: ${plural(row.reps, "rep")}`;
    const name = `Set ${row.set}${row.part ? ` ${row.part}` : ""}`;
    if (skipped(row)) return `${name}: skipped`;
    return `${name}: ${plural(row.reps, "rep")} at ${row.kg} kg${row.ended_early ? ", ended early" : ""}`;
  };
  const history = $("history");
  history.replaceChildren();
  const summary = state.summary || [];
  if (resting && logged.length) {
    const last = logged[logged.length - 1];
    history.append(element("strong", skipped(last) ? `Set ${last.set} skipped`
      : `Logged ${plural(last.reps, "rep")}${last.kg === null ? "" : ` at ${last.kg} kg`}`));
    const earlier = logged.slice(0, -1).map((row) => `${row.kg === null ? "Round" : "Set"} ${row.set}: ${row.reps}`).join(" · ");
    history.append([skipped(last) ? "" : capital(last.verdict), earlier].filter(Boolean).join(" · "));
  } else if (logged.length) {
    history.textContent = logged.map(describe).join(" · ");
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
  const timed = Boolean(set && set.timed);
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
  $("weight-row").hidden = timed;
  $("kg").textContent = set && set.kg !== null ? set.kg : "–";
  $("steppers").hidden = !set || timed || !waiting;

  const cue = $("cue-main");
  cue.className = "cue-main";
  if (!set) {
    cue.textContent = "";
    $("cue-sub").textContent = "";
  } else if (timed) {
    cue.textContent = capital(set.effort);
    $("cue-sub").textContent = `${clock(set.seconds)} a round · off the machine`;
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
  showPhoto();
}

function renderFooter() {
  const { phase, set } = state;
  const timed = Boolean(set && set.timed);
  const top = state.reps && state.reps.top;
  const count = state.reps ? state.reps.count : 0;
  const text = {
    starting: "Starting",
    connecting: "Looking for the machine",
    choose: "Choose a session.",
    ask: state.prompt && state.prompt.kind === "reps" ? "Time. How many reps?" : "Waiting for a weight.",
    ready: "Press the handle button to load when ready.",
    rest: timed ? "Resting. Start the next round when you are ready."
                : "Resting. The handle button starts the next set.",
    loaded: top ? "Top of the range. Press the handle button to finish the set."
                : "Loaded. Press the handle button again when the set is done.",
    paused: set && set.target ? `Paused at ${count} of ${range(set.target)}. Re-grip, then press the handle button to carry on.` : "",
    blocked: "The machine is loaded. Unload it with the handle button to continue.",
    timed_ready: "Press Start when you are ready.",
    timed: "Go. As many good reps as you can.",
    done: "Session complete.",
  }[phase] || state.message || "";
  // The count stays up while the link is reopened: the machine goes on counting without us.
  $("status").textContent = state.link && !FINAL.has(phase) ? "Lost the machine. Reconnecting…" : text;
  $("dots").hidden = phase !== "starting" && phase !== "connecting"; // still waiting: animated dots
  $("dot").className = `dot${phase === "loaded" || phase === "timed" ? " on" : ""}`;
  const active = ["ready", "rest", "loaded", "blocked", "paused"].includes(phase) && !timed;
  $("sim-button").hidden = !(state.dry_run && active);
  $("start-timer").hidden = !(timed && (phase === "timed_ready" || phase === "rest"));
  $("end-set").hidden = timed || !["ready", "rest", "paused"].includes(phase);
  $("skip-exercise").hidden = !["ready", "rest", "timed_ready"].includes(phase);
  $("end").hidden = FINAL.has(phase);
}

function numberForm(labelText, buttonText, max, onSubmit) {
  const form = element("form", undefined, "actions");
  const input = element("input");
  input.type = "number"; input.min = 0; input.max = max; input.id = "answer"; input.required = true;
  const label = element("label", labelText); label.htmlFor = "answer";
  const submit = element("button", buttonText, "primary"); submit.type = "submit";
  form.append(input, label, submit);
  form.addEventListener("submit", (event) => { event.preventDefault(); onSubmit(Number(input.value)); });
  return form;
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
  } else if (phase === "ask" && prompt && prompt.kind === "reps") {
    nodes.push(element("h2", "How many reps?"), element("p", "Type the number you got in that round."),
      numberForm("reps", "Save", 200, (value) => send("answer", value)));
  } else if (phase === "ask" && prompt) {
    nodes.push(element("h2", "Starting weight"), element("p", prompt.text.replace(/:$/, ".")),
      numberForm("kg", "Set weight", 75, (value) => send("answer", value)));
  } else if (phase === "done") {
    const praise = state.praise;
    if (praise) {
      const phrase = element("div", praise.text, "praise");
      phrase.lang = praise.lang; // the right letter shapes, and right-to-left where the script is
      phrase.dir = "auto";
      const say = element("div", undefined, "praise-say");
      say.append(element("span", `Say it: ${praise.say}`));
      const spoken = praise.audio && clip && clipFile === praise.audio.file; // no clip in hand, no button
      if (spoken) say.append(speaker());
      const sound = spoken && (praise.audio.kind === "human" ? `Recorded by ${praise.audio.by}` : "Computer voice");
      nodes.push(element("div", "Session complete", "label"), phrase, say,
        element("p", [praise.language, `“${praise.meaning}”`, praise.note, sound].filter(Boolean).join(" · "), "sub"));
    } else {
      nodes.push(element("h2", "Session complete"));
    }
    if (state.insight) { // the one thing to take from today
      const note = element("div", undefined, "insight");
      note.append(element("strong", state.insight.headline), element("span", state.insight.detail));
      nodes.push(note);
    }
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
  // Rebuilding a number form on every update would wipe what is being typed.
  const key = `${phase}:${prompt ? prompt.kind : ""}:${nodes.length}:${(state.summary || []).length}`;
  if (panel.dataset.key !== key || phase !== "ask") {
    panel.className = `panel${phase === "done" ? " done" : ""}`;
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
$("end-set").addEventListener("click", () => send("end_set"));
$("sim-button").addEventListener("click", () => send("button"));
$("start-timer").addEventListener("click", () => send("start_timer"));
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

// Between sets the photos alternate on their own; under load showPhoto() follows the cable.
setInterval(() => {
  if (state.phase !== "loaded") { frame += 1; showPhoto(); }
}, 1500);

addEventListener("resize", fit);
fit();
render();

if (token) {
  const events = new EventSource(`/events?t=${encodeURIComponent(token)}`);
  events.onmessage = (message) => {
    const before = state.phase;
    state = JSON.parse(message.data);
    if (before === "timed" && state.phase !== "timed") beep(); // the round's time is up
    if (state.phase === "done" && before !== "done") confetti();
    for (const file of pictures()) new Image().src = `/pictures/${file}`; // warm both frames
    loadClip();
    render();
    if (FINAL.has(state.phase)) events.close();
  };
  events.onerror = () => {
    if (FINAL.has(state.phase)) return;
    $("status").textContent = "Lost contact with the workout program. Run workout again to pick up where you left off.";
    $("dots").hidden = true;
  };
}
