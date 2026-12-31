"use strict";

const themeToggle = document.querySelector("#theme-toggle");
const systemTheme = matchMedia("(prefers-color-scheme: dark)");
const themeKey = "simple-inbox-theme";
const themeRoot = document.documentElement;

function syncThemeToggle() {
  const theme = themeRoot.dataset.theme;
  themeToggle.setAttribute("aria-pressed", String(theme === "dark" || (!theme && systemTheme.matches)));
}

try {
  const savedTheme = localStorage.getItem(themeKey);
  if (savedTheme === "light" || savedTheme === "dark") themeRoot.dataset.theme = savedTheme;
} catch {
  // Storage can be unavailable; the current page can still switch themes.
}
syncThemeToggle();
if (typeof systemTheme.addEventListener === "function") {
  systemTheme.addEventListener("change", syncThemeToggle);
} else if (typeof systemTheme.addListener === "function") {
  systemTheme.addListener(syncThemeToggle);
}
themeToggle.addEventListener("click", () => {
  const theme = themeToggle.getAttribute("aria-pressed") === "true" ? "light" : "dark";
  themeRoot.dataset.theme = theme;
  syncThemeToggle();
  try {
    localStorage.setItem(themeKey, theme);
  } catch {
    // Keep the current page's theme without persisting it.
  }
});

const form = document.querySelector("#capture-form");
const urlInput = document.querySelector("#video-url");
const saveButton = document.querySelector("#save-button");
const fileInput = document.querySelector("#upload-file");
const uploadButton = document.querySelector("#upload-button");
const formError = document.querySelector("#form-error");
const list = document.querySelector("#items");
const count = document.querySelector("#count");
const inboxMessage = document.querySelector("#inbox-message");
const searchInput = document.querySelector("#inbox-query");
const clearSearch = document.querySelector("#clear-search");
const typeFilters = document.querySelectorAll(".type-filters button");
const resetFilters = document.querySelector("#reset-filters");
const detail = document.querySelector("#detail");
const labels = { processing: "Processing", ready: "Ready", failed: "Failed" };
const types = { video: "Video", image: "Image", pdf: "PDF" };
let items = [];
let previousList;
let previousDetail;
let pollTimer;
let refreshGeneration = 0;
let searchTimer;
let searchQuery = "";
let activeType = "";
let filteredResults = false;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function badge(status) {
  return element("span", `status ${status}`, labels[status]);
}

function sourceLink(url) {
  const link = element("a", "source", url);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function itemSource(item) {
  return item.item_type === "video"
    ? sourceLink(item.url)
    : element("span", "source filename", item.original_filename);
}

async function request(path, options) {
  const response = await fetch(`/api/items${path}`, options);
  if (response.status === 204) return null;
  const result = await response.json();
  if (!response.ok) {
    throw new Error(typeof result.detail === "string" ? result.detail : "The request failed. Try again.");
  }
  return result;
}

function selectedId() {
  return Number(location.hash.match(/^#item-(\d+)$/)?.[1]) || null;
}

function renderList() {
  const id = selectedId();
  const state = JSON.stringify([id, filteredResults, items]);
  if (state === previousList) return;
  previousList = state;
  inboxMessage.hidden = items.length > 0;
  inboxMessage.textContent = filteredResults ? "No matching items."
    : "No saved items yet. Save a video link or upload an image or PDF to get started.";
  resetFilters.hidden = !(filteredResults && items.length === 0);
  count.textContent = `${items.length} ${items.length === 1 ? "item" : "items"}`;
  list.replaceChildren(...items.map((item) => {
    const row = element("li");
    const top = element("div", "item-top");
    const title = element("a", "item-title", item.title || item.original_filename || item.url);
    title.href = `#item-${item.id}`;
    if (item.id === id) title.setAttribute("aria-current", "true");
    top.append(title, badge(item.status));
    const source = element("div");
    source.append(element("span", "item-type", types[item.item_type]), itemSource(item));
    row.append(top, source);
    if (item.snippet) row.append(element("p", "search-snippet preview", item.snippet));
    if (item.error_reason) row.append(element("p", "notice preview", item.error_reason));
    return row;
  }));
}

function extractedSection(title, text, emptyText, hint) {
  const section = element("section", "details-section");
  section.append(element("h4", "", title));
  if (hint) section.append(element("p", "hint", hint));
  section.append(element("p", text ? "extracted" : "hint", text || emptyText));
  return section;
}

function imagePreview(item) {
  const preview = element("img", "image-preview");
  preview.alt = `Original image: ${item.original_filename}`;
  preview.addEventListener("error", () => { preview.hidden = true; });
  preview.src = `/api/items/${item.id}/file`;
  return preview;
}

function renderDetail(item) {
  const id = selectedId();
  const state = JSON.stringify([id, item]);
  if (state === previousDetail) return;
  previousDetail = state;
  const header = element("div", "panel-header");
  const heading = element("h2", "", "Saved item");
  heading.id = "detail-heading";
  header.append(heading);
  if (!item) {
    detail.replaceChildren(header, element("p", "placeholder", id
      ? "This item is not in your inbox."
      : "Select an item in your inbox to see its source and extracted text."));
    return;
  }
  header.append(badge(item.status));
  const body = element("div", "details-body");
  const isImage = item.item_type === "image";
  const isPdf = item.item_type === "pdf";
  body.append(element("h3", "", item.title || item.original_filename || "Video link"));
  if (isPdf) {
    const source = element("div", "pdf-source");
    source.append(element("span", "item-type", types.pdf), itemSource(item));
    const link = element("a", "", "Open PDF");
    link.href = `/api/items/${item.id}/file`;
    link.target = "_blank";
    link.rel = "noopener";
    source.append(link);
    body.append(source);
  } else {
    body.append(itemSource(item));
  }
  if (item.error_reason) body.append(element("p", "notice", item.error_reason));
  if (item.status === "processing") {
    const message = isPdf ? "Extracting text from the PDF…"
      : isImage ? "Extracting text from the image…" : "Extracting video text…";
    body.append(element("p", "hint", message));
  }
  const error = element("p", "notice");
  error.setAttribute("role", "alert");
  error.hidden = true;
  const actions = element("div", "actions");
  if (item.status === "failed") {
    const retry = element("button", "", "Retry");
    retry.addEventListener("click", () => performAction(retry, error, `/${id}/retry`, "POST"));
    actions.append(retry);
  }
  const remove = element("button", "danger", "Delete");
  remove.addEventListener("click", () => {
    if (window.confirm("Delete this saved item?")) {
      performAction(remove, error, `/${id}`, "DELETE");
    }
  });
  actions.append(remove);
  body.append(actions, error);
  if (isImage || isPdf) {
    if (isImage) body.append(imagePreview(item));
    body.append(
      extractedSection("Summary", item.summary, isPdf ? "No summary available." : "No description available."),
      extractedSection("Extracted text", item.extracted_text, "No extracted text available.",
        isPdf ? "Extracted from the PDF." : "Extracted from the image."));
  } else {
    body.append(
      extractedSection("Summary", item.summary, "No summary available."),
      extractedSection("On-screen text", item.screen_text, "No on-screen text available.",
        "Read from sampled video frames; some text may be missed."),
      extractedSection("Caption / description", item.caption,
        "No description available.", "Extracted from the video source."),
      extractedSection("Transcript", item.transcript, "No transcript available.",
        item.transcript_source === "auto_captions"
          ? "Extracted from auto-generated captions, which may contain errors."
          : item.transcript_source === "whisper"
            ? "Transcribed automatically from the video audio and may contain errors."
            : "Extracted from the video source."));
  }
  if (item.uncertain_notes) {
    const notes = extractedSection("Uncertain text", item.uncertain_notes);
    notes.classList.add("uncertain");
    body.append(notes);
  }
  detail.replaceChildren(header, body);
}

async function render() {
  renderList();
  const id = selectedId();
  const item = items.find((entry) => entry.id === id);
  if (item || !id || !filteredResults) {
    renderDetail(item);
    return;
  }
  const generation = refreshGeneration;
  const selected = await request(`/${id}`).catch(() => null);
  if (generation === refreshGeneration && id === selectedId()) renderDetail(selected);
}

async function refresh() {
  clearTimeout(searchTimer);
  clearTimeout(pollTimer);
  const generation = ++refreshGeneration;
  const params = new URLSearchParams();
  if (searchQuery) params.set("q", searchQuery);
  if (activeType) params.set("item_type", activeType);
  const query = params.toString();
  try {
    const result = await request(query ? `?${query}` : "");
    if (generation !== refreshGeneration) return;
    items = result;
    filteredResults = Boolean(query);
    if (inboxMessage.dataset.error) previousList = undefined;
    delete inboxMessage.dataset.error;
    render();
    if (items.some((item) => item.status === "processing")) {
      pollTimer = setTimeout(refresh, 1800);
    } else if (filteredResults) {
      pollTimer = setTimeout(refresh, 4000);
    }
  } catch {
    if (generation !== refreshGeneration) return;
    inboxMessage.textContent = "Could not load the inbox. Trying again…";
    inboxMessage.dataset.error = "true";
    inboxMessage.hidden = false;
    resetFilters.hidden = true;
    pollTimer = setTimeout(refresh, 4000);
  }
}

async function performAction(button, error, path, method) {
  button.disabled = true;
  error.hidden = true;
  try {
    await request(path, { method });
    if (method === "DELETE" && path === `/${selectedId()}`) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    await refresh();
  } catch (err) {
    error.textContent = err.message;
    error.hidden = false;
  } finally {
    button.disabled = false;
  }
}

async function capture(path, options, onSaved) {
  saveButton.disabled = uploadButton.disabled = true;
  formError.hidden = true;
  try {
    const item = await request(path, options);
    if (!filteredResults) items = [item, ...items.filter((entry) => entry.id !== item.id)];
    onSaved(item);
    render();
    await refresh();
  } catch (err) {
    formError.textContent = err.message;
    formError.hidden = false;
  } finally {
    saveButton.disabled = uploadButton.disabled = false;
  }
}

function setType(type) {
  activeType = type;
  typeFilters.forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.itemType === activeType));
  });
}

searchInput.addEventListener("input", () => {
  searchQuery = searchInput.value.trim();
  clearSearch.hidden = !searchInput.value;
  ++refreshGeneration;
  clearTimeout(pollTimer);
  clearTimeout(searchTimer);
  searchTimer = setTimeout(refresh, 180);
});
function resetSearch() {
  searchInput.value = searchQuery = "";
  searchInput.focus();
  clearSearch.hidden = true;
  refresh();
}
clearSearch.addEventListener("click", resetSearch);
typeFilters.forEach((button) => button.addEventListener("click", () => {
  setType(button.dataset.itemType);
  refresh();
}));
resetFilters.addEventListener("click", () => {
  setType("");
  resetSearch();
});

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (saveButton.disabled) return;
  capture("", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: urlInput.value }),
  }, () => form.reset());
});

uploadButton.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => {
  const file = fileInput.files[0];
  fileInput.value = "";
  if (!file) return;
  const data = new FormData();
  data.append("file", file);
  capture("/upload", { method: "POST", body: data }, (item) => {
    location.hash = `item-${item.id}`;
  });
});

window.addEventListener("hashchange", () => {
  render();
  if (selectedId()) {
    detail.focus({ preventScroll: true });
    if (matchMedia("(max-width: 46rem)").matches) detail.scrollIntoView();
  }
});
refresh();
