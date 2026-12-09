// LinkLite web page (XP-38). Creates short links through link-service and shows the click
// counts from analytics-service. User data is only ever inserted as text, never as HTML.
"use strict";

const REDIRECT_URL = document.querySelector('meta[name="redirect-url"]').content;
const ANALYTICS_URL = document.querySelector('meta[name="analytics-url"]').content;
const STORAGE_KEY = "linklite.links";
const MAX_LINKS = 10;

const form = document.getElementById("shorten-form");
const input = document.getElementById("url-input");
const button = document.getElementById("shorten-button");
const message = document.getElementById("message");
const result = document.getElementById("result");
const resultLink = document.getElementById("result-link");
const resultTarget = document.getElementById("result-target");
const copyButton = document.getElementById("copy-button");
const list = document.getElementById("links");
const empty = document.getElementById("empty");

const shortUrl = (code) => `${REDIRECT_URL}/${code}`;

function savedLinks() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY)) || [];
  } catch {
    return [];
  }
}

function saveLink(link) {
  const links = [link, ...savedLinks().filter((l) => l.code !== link.code)].slice(0, MAX_LINKS);
  localStorage.setItem(STORAGE_KEY, JSON.stringify(links));
}

function showMessage(text, kind) {
  message.textContent = text;
  message.className = `message ${kind || ""}`;
}

function errorText(body) {
  // link-service answers {"detail": "..."}; FastAPI validation errors give a list.
  if (typeof body?.detail === "string") return body.detail;
  return "Please enter a valid link, for example https://example.com";
}

async function clicksFor(code) {
  try {
    const response = await fetch(`${ANALYTICS_URL}/stats/${encodeURIComponent(code)}`);
    if (!response.ok) return "–";
    return String((await response.json()).total_clicks);
  } catch {
    return "–"; // analytics is best effort: the links still work without it
  }
}

function renderLinks() {
  const links = savedLinks();
  empty.hidden = links.length > 0;
  list.replaceChildren();
  for (const link of links) {
    const item = document.createElement("li");

    const info = document.createElement("div");
    info.className = "info";
    const anchor = document.createElement("a");
    anchor.href = shortUrl(link.code);
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    anchor.textContent = shortUrl(link.code).replace(/^https?:\/\//, "");
    const target = document.createElement("p");
    target.textContent = link.url;
    target.title = link.url;
    info.append(anchor, target);

    const clicks = document.createElement("div");
    clicks.className = "clicks";
    const count = document.createElement("strong");
    count.textContent = "…";
    const label = document.createElement("span");
    label.textContent = "clicks";
    clicks.append(count, label);

    item.append(info, clicks);
    list.append(item);
    // clicksFor never rejects (it answers "–" on any error), so nothing has to wait for it.
    void clicksFor(link.code).then((value) => {
      count.textContent = value;
    });
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = input.value.trim();
  if (!url) {
    showMessage("Paste a link first.", "error");
    return;
  }
  button.disabled = true;
  showMessage("Creating your short link…");
  try {
    const response = await fetch("/links", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      showMessage(errorText(body), "error");
      return;
    }
    saveLink({ code: body.code, url: body.url });
    resultLink.href = shortUrl(body.code);
    resultLink.textContent = shortUrl(body.code);
    resultTarget.textContent = `Opens ${body.url}`;
    result.hidden = false;
    input.value = "";
    showMessage("Done!", "ok");
    renderLinks();
  } catch {
    showMessage("Could not reach LinkLite. Is it running?", "error");
  } finally {
    button.disabled = false;
  }
});

copyButton.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(resultLink.href);
    copyButton.textContent = "Copied!";
  } catch {
    copyButton.textContent = "Select and copy";
  }
  setTimeout(() => {
    copyButton.textContent = "Copy";
  }, 1500);
});

document.getElementById("refresh-button").addEventListener("click", renderLinks);
window.addEventListener("focus", renderLinks);
renderLinks();
