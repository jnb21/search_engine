// Agentic Hotel Search: the page's behaviour. No framework; one search at a time.
//
// The server streams NDJSON (one JSON event per line): progress steps, then a question,
// a result or an error. All server text is inserted with textContent, never innerHTML,
// so hotel names, descriptions and Claude's reasons can never run as code.

const $ = (selector) => document.querySelector(selector);

const ui = {
  form: $("[data-search-form]"),
  request: $("#request"),
  searchButton: $("[data-search-button]"),
  sourceLabel: $("[data-source-label]"),
  providers: document.querySelectorAll("[data-provider]"),
  examples: document.querySelectorAll("[data-example]"),
  progress: $("[data-progress]"),
  question: $("[data-question]"),
  questionText: $("[data-question-text]"),
  answerForm: $("[data-answer-form]"),
  answer: $("#answer"),
  answerButton: $("[data-answer-button]"),
  error: $("[data-error]"),
  errorText: $("[data-error-text]"),
  retry: $("[data-retry]"),
  results: $("[data-results]"),
  summary: $("[data-summary]"),
  unsupported: $("[data-unsupported]"),
  noResults: $("[data-no-results]"),
  cards: $("[data-cards]"),
};

const SOURCE_TEXT = {
  liteapi: "Searching live hotel data (LiteAPI), in any city.",
  fixture: "Searching the local test data: 30 Montreal hotels.",
};
const STEPS = ["understanding", "searching", "explaining"];
const STORAGE_KEY = "hotel-search-provider";

let sessionId = null;
let busy = false;

// ---------- Data source ----------

function selectedProvider() {
  for (const input of ui.providers) {
    if (input.checked) return input.value;
  }
  return "fixture";
}

function showSource() {
  ui.sourceLabel.textContent = SOURCE_TEXT[selectedProvider()];
}

async function setUpSources() {
  let available = ["fixture"];
  try {
    const response = await fetch("/api/config");
    available = (await response.json()).providers;
  } catch {
    // Keep the local data available even if config fails.
  }
  let remembered = null;
  try {
    remembered = localStorage.getItem(STORAGE_KEY);
  } catch {
    // Private windows can refuse storage; the default is fine.
  }
  const wanted = available.includes(remembered) ? remembered : available.includes("liteapi") ? "liteapi" : "fixture";
  for (const input of ui.providers) {
    input.disabled = !available.includes(input.value);
    input.checked = input.value === wanted;
    if (input.disabled) input.closest("label").title = "Live search needs LITEAPI_KEY on the server.";
  }
  showSource();
}

for (const input of ui.providers) {
  input.addEventListener("change", () => {
    showSource();
    try {
      localStorage.setItem(STORAGE_KEY, selectedProvider());
    } catch {
      // Not saved; the choice still applies to this visit.
    }
  });
}

// ---------- States ----------

function show(element, visible) {
  element.hidden = !visible;
}

function resetView() {
  show(ui.progress, false);
  show(ui.question, false);
  show(ui.error, false);
  show(ui.results, false);
  for (const step of ui.progress.querySelectorAll("[data-step]")) step.removeAttribute("data-state");
}

function setBusy(value) {
  busy = value;
  ui.searchButton.disabled = value;
  ui.answerButton.disabled = value;
  ui.searchButton.textContent = value ? "Searching…" : "Search hotels";
}

function markProgress(step) {
  show(ui.progress, true);
  const index = STEPS.indexOf(step);
  ui.progress.querySelectorAll("[data-step]").forEach((item, i) => {
    if (i < index) item.dataset.state = "done";
    else if (i === index) item.dataset.state = "active";
  });
}

function finishProgress() {
  for (const item of ui.progress.querySelectorAll("[data-step]")) {
    if (item.dataset.state === "active") item.dataset.state = "done";
  }
}

function showError(message) {
  finishProgress();
  show(ui.question, false);
  ui.errorText.textContent = message;
  show(ui.error, true);
}

function showQuestion(event) {
  sessionId = event.session_id;
  ui.questionText.textContent = event.question;
  ui.answer.value = "";
  show(ui.question, true);
  ui.answer.focus();
}

// ---------- Results ----------

function formatPrice(amount, currency) {
  // The currency's own conventions: "CAD 179.00", "JPY 90,878" (yen have no minor unit).
  try {
    return new Intl.NumberFormat("en", { style: "currency", currency, currencyDisplay: "code" }).format(Number(amount));
  } catch {
    return `${amount} ${currency}`; // an unknown currency code: show the data as it is
  }
}

function label(word) {
  return word.replaceAll("_", " ");
}

function hotelCard(hotel, index, requestedArea) {
  const card = document.createElement("li");
  card.className = hotel.photo_url ? "card" : "card card--no-photo";
  card.style.setProperty("--i", index);

  if (hotel.photo_url) {
    const figure = document.createElement("figure");
    figure.className = "card__photo";
    const img = document.createElement("img");
    img.src = hotel.photo_url;
    img.alt = hotel.name;
    img.loading = "lazy";
    img.decoding = "async";
    // A broken photo is removed, never replaced by a stand-in.
    img.addEventListener("error", () => {
      figure.remove();
      card.classList.add("card--no-photo");
    });
    figure.append(img);
    card.append(figure);
  }

  const body = document.createElement("div");
  body.className = "card__body";

  const head = document.createElement("div");
  head.className = "card__head";
  const rank = document.createElement("span");
  rank.className = "card__rank";
  rank.textContent = String(index + 1).padStart(2, "0");
  const name = document.createElement("h3");
  name.className = "card__name";
  name.textContent = hotel.name;
  head.append(rank, name);

  const meta = document.createElement("p");
  meta.className = "card__meta";
  const price = document.createElement("span");
  price.className = "card__price";
  price.textContent = `${formatPrice(hotel.price_per_night, hotel.currency)} / night`;
  const rating = document.createElement("span");
  rating.textContent = hotel.rating === null ? "Unrated" : `Rating ${hotel.rating}/5`;
  meta.append(price, rating);
  if (hotel.distance_km !== null && requestedArea) {
    const distance = document.createElement("span");
    distance.textContent = `${hotel.distance_km.toFixed(1)} km from ${requestedArea}`;
    meta.append(distance);
  } else if (hotel.area) {
    const area = document.createElement("span");
    area.textContent = hotel.area;
    meta.append(area);
  }

  const reason = document.createElement("p");
  reason.className = "card__reason";
  const reasonLabel = document.createElement("span");
  reasonLabel.className = "card__reason-label";
  reasonLabel.textContent =
    hotel.reason_source === "claude" ? "Why it fits · written by Claude" : "Why it fits · from the data";
  const reasonText = document.createElement("span");
  reasonText.className = "card__reason-text";
  reasonText.textContent = hotel.reason;
  reason.append(reasonLabel, reasonText);

  body.append(head, meta, reason);

  if (hotel.amenities.length) {
    const amenities = document.createElement("ul");
    amenities.className = "card__amenities";
    amenities.setAttribute("aria-label", "Amenities");
    for (const amenity of hotel.amenities) {
      const chip = document.createElement("li");
      chip.className = "chip";
      chip.textContent = label(amenity);
      amenities.append(chip);
    }
    body.append(amenities);
  }

  card.append(body);
  return card;
}

function showResult(event) {
  // The steps have done their job; results replace them. (On an error they stay visible.)
  show(ui.progress, false);
  show(ui.question, false);
  ui.summary.textContent = event.summary;

  show(ui.unsupported, event.unsupported_requests.length > 0);
  ui.unsupported.textContent = event.unsupported_requests.length
    ? `Can't filter on: ${event.unsupported_requests.join(", ")}. Check it with the hotel.`
    : "";

  show(ui.noResults, Boolean(event.no_results_message));
  ui.noResults.textContent = event.no_results_message || "";

  ui.cards.replaceChildren(
    ...event.hotels.map((hotel, index) => hotelCard(hotel, index, event.requested_area)),
  );
  show(ui.results, true);
  ui.results.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}

// ---------- Talking to the server ----------

async function readEvents(response) {
  if (!response.ok) {
    let message = "Something went wrong. Try again.";
    try {
      const body = await response.json();
      if (response.status === 422) message = "Write your request in 1 to 500 characters.";
      else if (typeof body.detail === "string") message = body.detail;
    } catch {
      // Keep the generic message.
    }
    showError(message);
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) handle(JSON.parse(line));
    }
    if (done) break;
  }
}

function handle(event) {
  if (event.type === "progress") markProgress(event.step);
  else if (event.type === "question") showQuestion(event);
  else if (event.type === "result") showResult(event);
  else if (event.type === "error") showError(event.message);
}

async function post(url, body) {
  setBusy(true);
  try {
    await readEvents(
      await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    );
  } catch {
    showError("Could not reach the search server. Is it still running?");
  } finally {
    setBusy(false);
  }
}

// ---------- Events ----------

ui.form.addEventListener("submit", (event) => {
  event.preventDefault();
  const request = ui.request.value.trim();
  if (!request || busy) {
    ui.request.focus();
    return;
  }
  resetView();
  sessionId = null;
  markProgress("understanding");
  post("/api/search", { request, provider: selectedProvider() });
});

ui.request.addEventListener("keydown", (event) => {
  // Enter searches; Shift+Enter adds a line.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    ui.form.requestSubmit();
  }
});

ui.answerForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const answer = ui.answer.value.trim();
  if (!answer || busy || !sessionId) {
    ui.answer.focus();
    return;
  }
  show(ui.question, false);
  post("/api/answer", { session_id: sessionId, answer });
});

for (const button of ui.examples) {
  button.addEventListener("click", () => {
    ui.request.value = button.textContent.trim();
    ui.form.requestSubmit();
  });
}

ui.retry.addEventListener("click", () => {
  resetView();
  ui.request.focus();
  ui.request.select();
});

setUpSources();
