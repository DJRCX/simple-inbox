(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(root);
  else root.SimpleInboxMobile = factory(root);
})(globalThis, function (root) {
  "use strict";

  const storageKey = "simple-inbox-api-base-url";

  function normalizeApiBaseUrl(raw, { requireHttps = false } = {}) {
    const value = raw.trim();
    if (!value) return "";
    const error = "Enter an HTTP or HTTPS server URL without credentials, query, or fragment.";
    if (!/^https?:\/\/[^/\\]/i.test(value) || /[?#\\]/.test(value)) throw new Error(error);
    let url;
    try {
      url = new URL(value);
    } catch {
      throw new Error(error);
    }
    if (url.username || url.password) throw new Error(error);
    if (requireHttps && url.protocol !== "https:") {
      throw new Error("Use an https:// server URL in the Android app.");
    }
    return url.href.replace(/\/+$/, "");
  }

  function isNativeCapacitor(win = root) {
    return Boolean(win?.Capacitor?.isNativePlatform?.());
  }

  function getApiBaseUrl(options) {
    try {
      return normalizeApiBaseUrl(root.localStorage.getItem(storageKey) || "", options);
    } catch {
      return "";
    }
  }

  function setApiBaseUrl(url) {
    const base = normalizeApiBaseUrl(url);
    if (base) root.localStorage.setItem(storageKey, base);
    else root.localStorage.removeItem(storageKey);
    return base;
  }

  function apiUrl(path, baseUrl = getApiBaseUrl()) {
    return baseUrl.replace(/\/+$/, "") + "/" + path.replace(/^\/+/, "");
  }

  function extractSharedUrl(text) {
    for (const match of (text || "").matchAll(/https?:\/\/[^\s<>"]+/gi)) {
      const ipv6 = match[0].match(/^(https?:\/\/\[[a-f\d:]+\])[.,;:!?)\]}']*$/i);
      const url = ipv6 ? ipv6[1] : match[0].replace(/[.,;:!?)\]}']+$/, "");
      try {
        new URL(url);
        return url;
      } catch {
        // A malformed match should not hide a later valid URL.
      }
    }
    return "";
  }

  function decodeBase64ToFile(base64, filename, mimeType) {
    const bytes = Uint8Array.from(root.atob(base64), (char) => char.charCodeAt(0));
    return new root.File([bytes], filename, { type: mimeType });
  }

  class SessionExpiredError extends Error {}

  function createShareIntake({ waitingReason, saveLink, saveFile, report }) {
    const queue = [];
    let flushing = false;

    async function flush() {
      if (flushing || !queue.length) return;
      flushing = true;
      try {
        while (queue.length) {
          const reason = waitingReason();
          if (reason) {
            report(reason);
            return;
          }
          const item = queue.shift();
          try {
            report("Saving shared item…");
            if (item.url) await saveLink(item.url);
            else await saveFile(decodeBase64ToFile(item.base64, item.filename, item.mimeType));
            report("Shared item saved.");
          } catch (error) {
            if (error instanceof SessionExpiredError) queue.unshift(item);
            else report(error.message || "Could not save the shared item.", true);
          }
        }
      } finally {
        flushing = false;
      }
    }

    function receive(payload) {
      if (payload?.error) {
        report(payload.error, true);
        return;
      }
      if (typeof payload?.text === "string") {
        const url = extractSharedUrl(payload.text);
        if (!url) {
          report("The shared text did not contain a link.", true);
          return;
        }
        queue.push({ url });
      } else if (typeof payload?.base64 === "string" && payload.base64 &&
                 typeof payload.filename === "string" && payload.filename &&
                 typeof payload.mimeType === "string" &&
                 (payload.mimeType.startsWith("image/") || payload.mimeType === "application/pdf")) {
        queue.push(payload);
      } else {
        report("Share a link, image, or PDF.", true);
        return;
      }
      return flush();
    }

    return { receive, flush };
  }

  return {
    normalizeApiBaseUrl, isNativeCapacitor, getApiBaseUrl, setApiBaseUrl, apiUrl,
    extractSharedUrl, decodeBase64ToFile, createShareIntake, SessionExpiredError,
  };
});
