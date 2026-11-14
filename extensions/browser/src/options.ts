/**
 * PIME Chrome Extension Options Controller & UI.
 * Configures Brain URL, authentication token, paused capture mode, allowlists/denylists,
 * and default privacy tier with fail-safe DOM manipulations (zero innerHTML XSS).
 * Strictly validates that Brain URL points to local loopback (127.0.0.1 or localhost)
 * to prevent exfiltration of authentication tokens or user history to remote origins.
 */

import { ChromeStorageAdapter, MemoryStorageAdapter, type StorageAdapter } from "./queue";

export interface PimeOptions {
  brainUrl: string;
  authToken: string;
  paused: boolean;
  allowlist: string[];
  denylist: string[];
  defaultPrivacyTier: "local_only" | "sanitized_cloud";
}

export const DEFAULT_OPTIONS: PimeOptions = {
  brainUrl: "http://127.0.0.1:8420",
  authToken: "",
  paused: false,
  allowlist: [],
  denylist: [],
  defaultPrivacyTier: "local_only",
};

export const LOOPBACK_BRAIN_URL_REGEX = /^http:\/\/(?:127\.0\.0\.1|localhost)(?::\d+)?$/i;

export function isValidLoopbackBrainUrl(url: string): boolean {
  if (!url || typeof url !== "string") return false;
  const clean = url.trim().replace(/\/+$/, "");
  return LOOPBACK_BRAIN_URL_REGEX.test(clean);
}

export class OptionsController {
  private storage: StorageAdapter;
  private storageKey = "pime_options";

  constructor(storage?: StorageAdapter) {
    this.storage =
      storage ||
      (typeof chrome !== "undefined" && chrome?.storage?.local
        ? new ChromeStorageAdapter()
        : new MemoryStorageAdapter());
  }

  /**
   * Loads options from storage, falling back to DEFAULT_OPTIONS for missing fields.
   */
  async load(): Promise<PimeOptions> {
    const res = await this.storage.get(this.storageKey);
    const data = res[this.storageKey] || {};
    return {
      brainUrl: typeof data.brainUrl === "string" ? data.brainUrl : DEFAULT_OPTIONS.brainUrl,
      authToken: typeof data.authToken === "string" ? data.authToken : DEFAULT_OPTIONS.authToken,
      paused: typeof data.paused === "boolean" ? data.paused : DEFAULT_OPTIONS.paused,
      allowlist: Array.isArray(data.allowlist) ? data.allowlist : DEFAULT_OPTIONS.allowlist,
      denylist: Array.isArray(data.denylist) ? data.denylist : DEFAULT_OPTIONS.denylist,
      defaultPrivacyTier:
        data.defaultPrivacyTier === "sanitized_cloud" ? "sanitized_cloud" : "local_only",
    };
  }

  /**
   * Saves updated options into storage.
   * Validates that brainUrl is a strict loopback HTTP address.
   */
  async save(updates: Partial<PimeOptions>): Promise<PimeOptions> {
    const current = await this.load();

    const targetUrl = (updates.brainUrl ?? current.brainUrl).trim().replace(/\/+$/, "");
    if (!isValidLoopbackBrainUrl(targetUrl)) {
      throw new Error(
        "Brain URL must be a loopback HTTP URL (http://127.0.0.1[:port] or http://localhost[:port])"
      );
    }

    const merged: PimeOptions = {
      ...current,
      ...updates,
      brainUrl: targetUrl,
      authToken: (updates.authToken ?? current.authToken).trim(),
    };
    await this.storage.set({ [this.storageKey]: merged });
    return merged;
  }

  /**
   * Tests Brain liveness via GET /v1/health.
   */
  async testConnection(
    brainUrl: string,
    fetchFn: typeof fetch = globalThis.fetch
  ): Promise<{ ok: boolean; message: string; data?: any }> {
    const cleanUrl = brainUrl.trim().replace(/\/+$/, "");
    if (!isValidLoopbackBrainUrl(cleanUrl)) {
      return {
        ok: false,
        message:
          "Brain URL must be a loopback HTTP URL (http://127.0.0.1[:port] or http://localhost[:port])",
      };
    }

    try {
      const resp = await fetchFn(`${cleanUrl}/v1/health`, {
        method: "GET",
        headers: { "Accept": "application/json" },
      });

      if (!resp.ok) {
        return {
          ok: false,
          message: `Connection failed: HTTP ${resp.status} ${resp.statusText}`,
        };
      }

      const data = await resp.json();
      return {
        ok: true,
        message: `Connected successfully! Brain status: ${data.status || "healthy"}`,
        data,
      };
    } catch (err: any) {
      return {
        ok: false,
        message: `Connection error: ${err.message || String(err)}`,
      };
    }
  }
}

export function parseList(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((s) => s.trim().toLowerCase())
    .filter((s) => s.length > 0);
}

export function formatList(list: string[]): string {
  return list.join("\n");
}

// ----------------------------------------------------------------------------
// Options Page DOM Binding (Guarded for Node / Vitest safety)
// ----------------------------------------------------------------------------

export function setupOptionsUI(doc: Document = globalThis.document): void {
  if (!doc || !doc.getElementById) return;

  const brainUrlInput = doc.getElementById("brainUrl") as HTMLInputElement | null;
  const authTokenInput = doc.getElementById("authToken") as HTMLInputElement | null;
  const pausedInput = doc.getElementById("paused") as HTMLInputElement | null;
  const allowlistInput = doc.getElementById("allowlist") as HTMLTextAreaElement | null;
  const denylistInput = doc.getElementById("denylist") as HTMLTextAreaElement | null;
  const privacyTierSelect = doc.getElementById("defaultPrivacyTier") as HTMLSelectElement | null;
  const statusEl = doc.getElementById("status") as HTMLElement | null;
  const form = doc.getElementById("optionsForm") as HTMLFormElement | null;
  const testConnBtn = doc.getElementById("testConnectionBtn") as HTMLButtonElement | null;
  const togglePauseBtn = doc.getElementById("togglePauseBtn") as HTMLButtonElement | null;
  const flushQueueBtn = doc.getElementById("flushQueueBtn") as HTMLButtonElement | null;

  if (!brainUrlInput || !authTokenInput || !form) return;

  const controller = new OptionsController();

  const showStatus = (msg: string, isError = false) => {
    if (statusEl) {
      statusEl.textContent = msg;
      statusEl.className = isError ? "status-msg error" : "status-msg success";
      setTimeout(() => {
        if (statusEl.textContent === msg) {
          statusEl.textContent = "";
          statusEl.className = "status-msg";
        }
      }, 4000);
    }
  };

  // Populate form with current options
  controller.load().then((opts) => {
    brainUrlInput.value = opts.brainUrl;
    authTokenInput.value = opts.authToken;
    if (pausedInput) pausedInput.checked = opts.paused;
    if (allowlistInput) allowlistInput.value = formatList(opts.allowlist);
    if (denylistInput) denylistInput.value = formatList(opts.denylist);
    if (privacyTierSelect) privacyTierSelect.value = opts.defaultPrivacyTier;
    if (togglePauseBtn) {
      togglePauseBtn.textContent = opts.paused ? "Resume Capture" : "Pause Capture";
    }
  });

  // Handle Form Submission
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const isPaused = pausedInput ? pausedInput.checked : false;
      await controller.save({
        brainUrl: brainUrlInput.value,
        authToken: authTokenInput.value,
        paused: isPaused,
        allowlist: allowlistInput ? parseList(allowlistInput.value) : [],
        denylist: denylistInput ? parseList(denylistInput.value) : [],
        defaultPrivacyTier:
          privacyTierSelect?.value === "sanitized_cloud" ? "sanitized_cloud" : "local_only",
      });
      // Minor 3.1: sync toggle button text on form submit
      if (togglePauseBtn) {
        togglePauseBtn.textContent = isPaused ? "Resume Capture" : "Pause Capture";
      }
      showStatus("Settings saved successfully.");
    } catch (err: any) {
      showStatus(`Failed to save: ${err.message}`, true);
    }
  });

  // Handle Test Connection
  if (testConnBtn) {
    testConnBtn.addEventListener("click", async () => {
      showStatus("Testing connection...");
      const res = await controller.testConnection(brainUrlInput.value);
      showStatus(res.message, !res.ok);
    });
  }

  // Handle Toggle Pause Button
  if (togglePauseBtn) {
    togglePauseBtn.addEventListener("click", async () => {
      const current = await controller.load();
      const updated = await controller.save({ paused: !current.paused });
      if (pausedInput) pausedInput.checked = updated.paused;
      togglePauseBtn.textContent = updated.paused ? "Resume Capture" : "Pause Capture";
      showStatus(updated.paused ? "Capture paused." : "Capture resumed.");
    });
  }

  // Handle Flush Queue Now Button
  if (flushQueueBtn) {
    flushQueueBtn.addEventListener("click", async () => {
      showStatus("Flushing queue...");
      if (typeof chrome !== "undefined" && chrome?.runtime?.sendMessage) {
        chrome.runtime.sendMessage({ type: "FLUSH_QUEUE" }, (resp) => {
          if (chrome.runtime.lastError) {
            showStatus(`Flush error: ${chrome.runtime.lastError.message}`, true);
          } else if (resp) {
            showStatus(`Flushed ${resp.flushed ?? 0} events (${resp.remaining ?? 0} remaining).`);
          } else {
            showStatus("Flush requested.");
          }
        });
      } else {
        showStatus("Extension background runtime not available.", true);
      }
    });
  }
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => setupOptionsUI(document));
  } else {
    setupOptionsUI(document);
  }
}
