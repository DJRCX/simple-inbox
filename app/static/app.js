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
const inboxView = document.querySelector("#inbox-view");
const startupStatus = document.querySelector("#startup-status");
const authView = document.querySelector("#auth-view");
const authForm = document.querySelector("#auth-form");
const authHeading = document.querySelector("#auth-heading");
const authPassword = document.querySelector("#auth-password");
const authSubmit = document.querySelector("#auth-submit");
const authToggle = document.querySelector("#auth-toggle");
const authError = document.querySelector("#auth-error");
const authMessage = document.querySelector("#auth-message");
const account = document.querySelector("#account");
const accountEmail = document.querySelector("#account-email");
const signOut = document.querySelector("#sign-out");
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
let authConfig;
let session;
let sessionGeneration = 0;
let refreshSession;
let signingUp = false;
let detailObjectURL;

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

function sessionKey() {
  return `simple-inbox-session:${authConfig.supabase_url}`;
}

function storeSession(value) {
  session = value;
  try {
    if (value) localStorage.setItem(sessionKey(), JSON.stringify(value));
    else localStorage.removeItem(sessionKey());
  } catch {
    // The current tab can still use an in-memory session.
  }
}

function updateAuthNotice(node, message = "") {
  node.textContent = message;
  node.hidden = !message;
}

function showInbox(user) {
  authView.hidden = true;
  inboxView.hidden = false;
  account.hidden = !user;
  accountEmail.textContent = user?.email || "";
  refresh();
}

function showSignIn(message) {
  storeSession(null);
  ++sessionGeneration;
  ++refreshGeneration;
  clearTimeout(searchTimer);
  clearTimeout(pollTimer);
  clearDetailObjectURL();
  items = [];
  previousDetail = previousList = undefined;
  inboxView.hidden = account.hidden = true;
  accountEmail.textContent = "";
  list.replaceChildren();
  detail.replaceChildren();
  form.reset();
  formError.hidden = true;
  saveButton.disabled = uploadButton.disabled = false;
  authView.hidden = false;
  authForm.reset();
  updateAuthNotice(authMessage);
  updateAuthNotice(authError, message);
}

async function supabaseAuth(path, { body, token } = {}) {
  const headers = { apikey: authConfig.supabase_anon_key };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body) headers["Content-Type"] = "application/json";
  return fetch(`${authConfig.supabase_url}/auth/v1/${path}`, {
    method: "POST", headers, body: body ? JSON.stringify(body) : undefined,
  });
}

function refreshAccessToken(expired) {
  if (!refreshSession) {
    refreshSession = (async () => {
      try {
        const response = await supabaseAuth("token?grant_type=refresh_token", {
          body: { refresh_token: expired.refresh_token },
        });
        if (!response.ok) return;
        const renewed = await response.json();
        if (session === expired && renewed.access_token && renewed.refresh_token) storeSession(renewed);
      } catch {
        // Reauthenticate when the session could not be refreshed.
      } finally {
        refreshSession = null;
      }
    })();
  }
  return refreshSession;
}

async function authenticatedFetch(url, options) {
  if (authConfig.mode === "local") return fetch(url, options);
  const generation = sessionGeneration;
  const original = session;
  const send = (token) => {
    const headers = new Headers(options?.headers);
    headers.set("Authorization", `Bearer ${token}`);
    return fetch(url, { ...options, headers, cache: "no-store" });
  };
  if (!original) throw new Error("Sign in to continue.");
  let response = await send(original.access_token);
  if (response.status === 401 && generation === sessionGeneration) {
    if (original === session && original.refresh_token) await refreshAccessToken(original);
    if (generation === sessionGeneration && session !== original) {
      response = await send(session.access_token);
    }
    if (response.status === 401 && generation === sessionGeneration) {
      showSignIn("Your session has expired. Sign in again to continue.");
    }
  }
  if (generation !== sessionGeneration) throw new Error("Sign in to continue.");
  return response;
}

async function request(path, options) {
  const generation = sessionGeneration;
  const response = await authenticatedFetch(`/api/items${path}`, options);
  if (response.status === 204) return null;
  const result = await response.json();
  if (generation !== sessionGeneration) throw new Error("Sign in to continue.");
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
  setFileURL(preview, "src", item);
  return preview;
}

function clearDetailObjectURL() {
  if (detailObjectURL) URL.revokeObjectURL(detailObjectURL);
  detailObjectURL = undefined;
}

async function setFileURL(node, attribute, item, notice) {
  const path = `/api/items/${item.id}/file`;
  if (authConfig.mode === "local") {
    node[attribute] = path;
    return;
  }
  node.hidden = true;
  try {
    const response = await authenticatedFetch(path);
    if (!response.ok) throw new Error("File unavailable.");
    const blob = await response.blob();
    if (!node.isConnected) return;
    detailObjectURL = URL.createObjectURL(blob);
    node[attribute] = detailObjectURL;
    node.hidden = false;
    if (notice) notice.hidden = true;
  } catch {
    if (notice) notice.textContent = "PDF unavailable.";
  }
}

function renderDetail(item) {
  const id = selectedId();
  const state = JSON.stringify([id, item]);
  if (state === previousDetail) return;
  previousDetail = state;
  clearDetailObjectURL();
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
    link.target = "_blank";
    link.rel = "noopener";
    source.append(link);
    if (authConfig.mode === "supabase") {
      const notice = element("span", "hint", "Loading PDF…");
      notice.setAttribute("role", "status");
      source.append(notice);
      setFileURL(link, "href", item, notice);
    } else {
      setFileURL(link, "href", item);
    }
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
  if (inboxView.hidden) return;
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
  if (inboxView.hidden) return;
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
  const generation = sessionGeneration;
  button.disabled = true;
  error.hidden = true;
  try {
    await request(path, { method });
    if (generation !== sessionGeneration) return;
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
  const generation = sessionGeneration;
  saveButton.disabled = uploadButton.disabled = true;
  formError.hidden = true;
  try {
    const item = await request(path, options);
    if (generation !== sessionGeneration) return;
    if (!filteredResults) items = [item, ...items.filter((entry) => entry.id !== item.id)];
    onSaved(item);
    render();
    await refresh();
  } catch (err) {
    if (generation !== sessionGeneration) return;
    formError.textContent = err.message;
    formError.hidden = false;
  } finally {
    if (generation === sessionGeneration) saveButton.disabled = uploadButton.disabled = false;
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
  if (inboxView.hidden) return;
  render();
  if (selectedId()) {
    detail.focus({ preventScroll: true });
    if (matchMedia("(max-width: 46rem)").matches) detail.scrollIntoView();
  }
});

authToggle.addEventListener("click", () => {
  signingUp = !signingUp;
  authHeading.textContent = authSubmit.textContent = signingUp ? "Sign up" : "Sign in";
  authToggle.textContent = signingUp ? "Back to sign in" : "Create an account";
  authPassword.autocomplete = signingUp ? "new-password" : "current-password";
  updateAuthNotice(authError);
  updateAuthNotice(authMessage);
});

authForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  authSubmit.disabled = authToggle.disabled = true;
  updateAuthNotice(authError);
  updateAuthNotice(authMessage);
  const email = authForm.elements.email.value.trim();
  const password = authPassword.value;
  try {
    const path = signingUp ? `signup?redirect_to=${encodeURIComponent(location.origin)}`
      : "token?grant_type=password";
    const response = await supabaseAuth(path, { body: { email, password } });
    const result = await response.json();
    if (!response.ok) {
      updateAuthNotice(authError, result.msg || result.error_description || "Authentication failed. Try again.");
    } else if (result.access_token && result.refresh_token) {
      storeSession(result);
      await loadAccount();
    } else if (signingUp) {
      updateAuthNotice(authMessage, "Check your email to confirm your account, then sign in.");
    } else {
      updateAuthNotice(authError, "Authentication failed. Try again.");
    }
  } catch {
    updateAuthNotice(authError, "Could not reach the sign-in service. Try again.");
  } finally {
    authPassword.value = "";
    authSubmit.disabled = authToggle.disabled = false;
  }
});

signOut.addEventListener("click", () => {
  const token = session?.access_token;
  showSignIn();
  history.replaceState(null, "", location.pathname + location.search);
  if (signingUp) authToggle.click();
  authForm.elements.email.focus();
  if (token) supabaseAuth("logout?scope=local", { token }).catch(() => {});
});

window.addEventListener("pagehide", (event) => {
  if (!event.persisted) clearDetailObjectURL();
});

async function loadAccount() {
  const response = await authenticatedFetch("/api/me");
  if (!response.ok) throw new Error("Could not check your account.");
  const { user } = await response.json();
  showInbox(user);
}

async function initialize() {
  try {
    const response = await fetch("/api/auth/config", { cache: "no-store" });
    if (!response.ok) throw new Error("Could not load configuration.");
    authConfig = await response.json();
  } catch {
    startupStatus.textContent = "Could not load Simple Inbox. Reload the page to try again.";
    return;
  }
  startupStatus.hidden = true;
  if (authConfig.mode === "local") {
    showInbox();
    return;
  }
  try {
    session = JSON.parse(localStorage.getItem(sessionKey()));
  } catch {
    session = null;
  }
  if (session?.access_token && session.refresh_token) {
    try {
      await loadAccount();
    } catch {
      if (session) showSignIn("Could not check your account. Sign in again to continue.");
    }
  } else {
    showSignIn();
  }
}

initialize();
