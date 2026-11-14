/**
 * PIME Chrome Extension Background Service Worker & Dwell Tracker.
 * Tracks active focused tab dwell time (8000ms gate), captures search queries and AI chat turns,
 * enforces client-side privacy filters, and enqueues events to EventBatchQueue.
 */

import { isUrlBlocked, sanitizeUrlAndExtractSearchQuery } from "./privacy";
import { EventBatchQueue, type EventIn, ChromeStorageAdapter, type StorageAdapter } from "./queue";

export interface TabMeta {
  url: string;
  title?: string;
  incognito?: boolean;
  snippet?: string;
}

export interface AiChatMeta {
  url: string;
  title?: string;
  incognito?: boolean;
  turns: Array<{ role: "user" | "assistant"; text: string }>;
}

export interface TrackerConfig {
  allowlist?: string[];
  denylist?: string[];
  paused?: boolean;
  defaultPrivacyTier?: "local_only" | "sanitized_cloud";
  dwellThresholdMs?: number;
}

interface ActiveVisit {
  tabId: number;
  url: string;
  title: string;
  domain: string;
  snippet: string;
  incognito: boolean;
  focused: boolean;
  focusStartTime: number | null;
  accumulatedDwellMs: number;
  settledEmitted: boolean;
  timerId: ReturnType<typeof setTimeout> | null;
}

export class DwellTracker {
  private queue: EventBatchQueue;
  private nowFn: () => number;
  private config: TrackerConfig;
  private dwellThresholdMs: number;
  private activeVisits = new Map<number, ActiveVisit>();

  constructor(options: {
    queue: EventBatchQueue;
    nowFn?: () => number;
    config?: TrackerConfig;
  }) {
    this.queue = options.queue;
    this.nowFn = options.nowFn || (() => Date.now());
    this.config = {
      allowlist: [],
      denylist: [],
      paused: false,
      defaultPrivacyTier: "local_only",
      ...options.config,
    };
    this.dwellThresholdMs = this.config.dwellThresholdMs ?? 8000;
  }

  updateConfig(newConfig: Partial<TrackerConfig>): void {
    this.config = { ...this.config, ...newConfig };
    if (newConfig.dwellThresholdMs !== undefined) {
      this.dwellThresholdMs = newConfig.dwellThresholdMs;
    }
    // If paused became true, cancel all prompt timers and drop active visits
    if (this.config.paused) {
      for (const visit of this.activeVisits.values()) {
        this.clearVisitTimer(visit);
      }
      this.activeVisits.clear();
      this.persistActiveVisits();
    }
  }

  getConfig(): TrackerConfig {
    return { ...this.config };
  }

  isBlocked(url: string, incognito?: boolean): boolean {
    if (this.config.paused) return true;
    if (incognito) return true;
    return isUrlBlocked(url, {
      allowlist: this.config.allowlist,
      denylist: this.config.denylist,
    });
  }

  private clearVisitTimer(visit: ActiveVisit): void {
    if (visit.timerId !== null) {
      clearTimeout(visit.timerId);
      visit.timerId = null;
    }
  }

  private scheduleVisitTimer(visit: ActiveVisit): void {
    this.clearVisitTimer(visit);
    if (visit.settledEmitted || !visit.focused || visit.focusStartTime === null) {
      return;
    }
    const activeMs =
      visit.accumulatedDwellMs + Math.max(0, this.nowFn() - visit.focusStartTime);
    const remainingMs = Math.max(0, this.dwellThresholdMs - activeMs);
    if (remainingMs <= 0) {
      this.checkAndEmitSettled(visit);
    } else {
      visit.timerId = setTimeout(() => {
        visit.timerId = null;
        if (visit.focused && visit.focusStartTime !== null) {
          const delta = Math.max(0, this.nowFn() - visit.focusStartTime);
          visit.accumulatedDwellMs += delta;
          visit.focusStartTime = this.nowFn();
          this.checkAndEmitSettled(visit);
        }
      }, remainingMs);
    }
  }

  private async persistActiveVisits(): Promise<void> {
    if (typeof chrome !== "undefined" && chrome?.storage?.session) {
      try {
        const serializable: Record<string, any> = {};
        for (const [tabId, v] of this.activeVisits.entries()) {
          serializable[String(tabId)] = {
            tabId: v.tabId,
            url: v.url,
            title: v.title,
            domain: v.domain,
            snippet: v.snippet,
            incognito: v.incognito,
            focused: v.focused,
            focusStartTime: v.focusStartTime,
            accumulatedDwellMs: v.accumulatedDwellMs,
            settledEmitted: v.settledEmitted,
          };
        }
        await chrome.storage.session.set({ pime_active_visits: serializable });
      } catch {
        // Session storage failure safely ignored
      }
    }
  }

  restoreVisits(data: Record<string, any>): void {
    for (const [key, v] of Object.entries(data)) {
      const tabId = Number(key);
      if (!isNaN(tabId) && v?.url && !this.isBlocked(v.url, v.incognito)) {
        const visit: ActiveVisit = {
          tabId,
          url: v.url,
          title: v.title || "",
          domain: v.domain || "",
          snippet: v.snippet || "",
          incognito: Boolean(v.incognito),
          focused: Boolean(v.focused),
          focusStartTime: v.focusStartTime,
          accumulatedDwellMs: v.accumulatedDwellMs || 0,
          settledEmitted: Boolean(v.settledEmitted),
          timerId: null,
        };
        this.activeVisits.set(tabId, visit);
        if (visit.focused) {
          this.scheduleVisitTimer(visit);
        }
      }
    }
  }

  /**
   * Records active focus on a tab.
   * Finalizes any prior visit on this tab if URL changed, and resets timer cleanly.
   * If new URL is blocked or incognito, drops prior visit without leaking.
   */
  async recordFocus(tabId: number, meta: TabMeta): Promise<void> {
    const now = this.nowFn();
    const isNewBlocked = this.isBlocked(meta.url, meta.incognito);
    const existingVisit = this.activeVisits.get(tabId);

    // If there was an existing visit on this tab
    if (existingVisit) {
      this.clearVisitTimer(existingVisit);

      // If URL changed or new URL is blocked/incognito
      if (existingVisit.url !== meta.url || isNewBlocked) {
        // Accumulate dwell on the prior visit
        if (existingVisit.focused && existingVisit.focusStartTime !== null) {
          const delta = Math.max(0, now - existingVisit.focusStartTime);
          existingVisit.accumulatedDwellMs += delta;
          existingVisit.focused = false;
          existingVisit.focusStartTime = null;
        }

        // Evaluate prior visit ONLY if >= dwellThresholdMs and not blocked
        if (
          existingVisit.accumulatedDwellMs >= this.dwellThresholdMs &&
          !existingVisit.settledEmitted &&
          !this.isBlocked(existingVisit.url, existingVisit.incognito)
        ) {
          await this.checkAndEmitSettled(existingVisit);
        }

        // Clean up previous visit entry
        this.activeVisits.delete(tabId);
        await this.persistActiveVisits();

        // If the new URL is blocked or incognito, stop here
        if (isNewBlocked) {
          return;
        }
      } else {
        // Same URL being refocused or updated with new snippet/title
        if (meta.title) existingVisit.title = meta.title;
        if (meta.snippet) existingVisit.snippet = meta.snippet;

        if (!existingVisit.focused) {
          existingVisit.focused = true;
          existingVisit.focusStartTime = now;
        }
        this.scheduleVisitTimer(existingVisit);
        await this.persistActiveVisits();
        return;
      }
    } else if (isNewBlocked) {
      return;
    }

    // Start a fresh visit for the new allowed URL
    const sanitized = sanitizeUrlAndExtractSearchQuery(meta.url);
    const visit: ActiveVisit = {
      tabId,
      url: meta.url,
      title: meta.title || "",
      domain: sanitized.domain,
      snippet: meta.snippet || "",
      incognito: Boolean(meta.incognito),
      focused: true,
      focusStartTime: now,
      accumulatedDwellMs: 0,
      settledEmitted: false,
      timerId: null,
    };
    this.activeVisits.set(tabId, visit);
    this.scheduleVisitTimer(visit);
    await this.persistActiveVisits();
  }

  /**
   * Records tab blur (switched tab, window lost focus).
   * Pauses active dwell clock and checks if dwell threshold was reached.
   */
  async recordBlur(tabId: number): Promise<void> {
    const visit = this.activeVisits.get(tabId);
    if (!visit) return;

    this.clearVisitTimer(visit);
    const now = this.nowFn();
    if (visit.focused && visit.focusStartTime !== null) {
      const delta = Math.max(0, now - visit.focusStartTime);
      visit.accumulatedDwellMs += delta;
      visit.focused = false;
      visit.focusStartTime = null;
    }

    await this.checkAndEmitSettled(visit);
    await this.persistActiveVisits();
  }

  /**
   * Records tab closed or navigated away.
   * Finalizes dwell accumulation, emits if >= 8000ms, and cleans up tab state.
   */
  async recordUnload(tabId: number): Promise<void> {
    const visit = this.activeVisits.get(tabId);
    if (!visit) return;

    this.clearVisitTimer(visit);
    await this.recordBlur(tabId);
    this.activeVisits.delete(tabId);
    await this.persistActiveVisits();
  }

  /**
   * Periodic clock tick checking currently focused tabs.
   */
  async tick(): Promise<void> {
    const now = this.nowFn();
    for (const visit of this.activeVisits.values()) {
      if (visit.focused && visit.focusStartTime !== null) {
        const delta = Math.max(0, now - visit.focusStartTime);
        const currentTotal = visit.accumulatedDwellMs + delta;
        if (currentTotal >= this.dwellThresholdMs && !visit.settledEmitted) {
          visit.accumulatedDwellMs = currentTotal;
          visit.focusStartTime = now;
          await this.checkAndEmitSettled(visit);
        }
      }
    }
  }

  private async checkAndEmitSettled(visit: ActiveVisit): Promise<void> {
    if (visit.settledEmitted) return;
    if (visit.accumulatedDwellMs < this.dwellThresholdMs) return;
    if (this.isBlocked(visit.url, visit.incognito)) return;

    this.clearVisitTimer(visit);
    visit.settledEmitted = true;
    const sanitized = sanitizeUrlAndExtractSearchQuery(visit.url);

    const event: EventIn = {
      source: "browser_visit",
      event_type: "page_visit",
      timestamp: new Date(this.nowFn()).toISOString(),
      domain_or_app: sanitized.domain || visit.domain,
      title: visit.title,
      content_text: visit.snippet,
      raw_payload: {
        url: sanitized.cleanUrl,
        dwell_ms: visit.accumulatedDwellMs,
      },
      privacy_tier: this.config.defaultPrivacyTier || "local_only",
    };

    await this.queue.enqueue(event);
    await this.persistActiveVisits();
  }

  /**
   * Handles navigation events and emits search queries immediately.
   */
  async handleNavigation(meta: TabMeta): Promise<void> {
    if (this.isBlocked(meta.url, meta.incognito)) return;

    const sanitized = sanitizeUrlAndExtractSearchQuery(meta.url);
    if (sanitized.searchQuery) {
      const event: EventIn = {
        source: "browser_search",
        event_type: "search_query",
        timestamp: new Date(this.nowFn()).toISOString(),
        domain_or_app: sanitized.domain,
        title: meta.title || sanitized.searchQuery,
        content_text: sanitized.searchQuery,
        raw_payload: {
          query: sanitized.searchQuery,
          engine: sanitized.engine,
          clean_url: sanitized.cleanUrl,
        },
        privacy_tier: this.config.defaultPrivacyTier || "local_only",
      };

      await this.queue.enqueue(event);
    }
  }

  /**
   * Handles AI conversation turns from ChatGPT, Claude, and Gemini.
   * ALWAYS sets privacy_tier: "local_only".
   */
  async handleAiChatTurns(meta: AiChatMeta): Promise<void> {
    if (this.isBlocked(meta.url, meta.incognito)) return;
    if (!meta.turns || meta.turns.length === 0) return;

    const sanitized = sanitizeUrlAndExtractSearchQuery(meta.url);
    const contentText = meta.turns.map((t) => `${t.role}: ${t.text}`).join("\n\n");

    const event: EventIn = {
      source: "ai_chat",
      event_type: "ai_chat_turn",
      timestamp: new Date(this.nowFn()).toISOString(),
      domain_or_app: sanitized.domain,
      title: meta.title || "AI Chat",
      content_text: contentText,
      raw_payload: {
        url: sanitized.cleanUrl,
        turns: meta.turns,
      },
      // ALWAYS local_only for AI chat turns regardless of options
      privacy_tier: "local_only",
    };

    await this.queue.enqueue(event);
  }

  destroy(): void {
    for (const visit of this.activeVisits.values()) {
      this.clearVisitTimer(visit);
    }
    this.activeVisits.clear();
  }
}

// ----------------------------------------------------------------------------
// Chrome Service Worker Initialization (Guarded for Node / Vitest safety)
// ----------------------------------------------------------------------------

export interface PimeStorageOptions {
  brainUrl?: string;
  authToken?: string;
  paused?: boolean;
  allowlist?: string[];
  denylist?: string[];
  defaultPrivacyTier?: "local_only" | "sanitized_cloud";
}

let globalQueue: EventBatchQueue | null = null;
let globalTracker: DwellTracker | null = null;

export async function initBackgroundService(storage?: StorageAdapter): Promise<{
  queue: EventBatchQueue;
  tracker: DwellTracker;
}> {
  const queue = new EventBatchQueue({ storage });
  const storageAdapter = storage || new ChromeStorageAdapter();

  const stored = await storageAdapter.get("pime_options");
  const options: PimeStorageOptions = stored.pime_options || {};

  const tracker = new DwellTracker({
    queue,
    config: {
      allowlist: options.allowlist || [],
      denylist: options.denylist || [],
      paused: Boolean(options.paused),
      defaultPrivacyTier: options.defaultPrivacyTier || "local_only",
    },
  });

  // Restore sessions from storage.session if present
  if (typeof chrome !== "undefined" && chrome?.storage?.session) {
    try {
      const sess = await chrome.storage.session.get("pime_active_visits");
      if (sess?.pime_active_visits) {
        tracker.restoreVisits(sess.pime_active_visits);
      }
    } catch {
      // Ignored
    }
  }

  globalQueue = queue;
  globalTracker = tracker;

  return { queue, tracker };
}

if (typeof chrome !== "undefined" && chrome?.runtime && chrome?.tabs) {
  // Bootstrap service worker
  initBackgroundService().then(({ queue, tracker }) => {
    // 1. Sync options changes dynamically
    if (chrome?.storage?.onChanged) {
      chrome.storage.onChanged.addListener((changes, areaName) => {
        if (areaName === "local" && changes.pime_options) {
          const opts: PimeStorageOptions = changes.pime_options.newValue || {};
          tracker.updateConfig({
            allowlist: opts.allowlist || [],
            denylist: opts.denylist || [],
            paused: Boolean(opts.paused),
            defaultPrivacyTier: opts.defaultPrivacyTier || "local_only",
          });
        }
      });
    }

    // 2. Tab activation (switching tabs)
    chrome.tabs.onActivated.addListener(async (activeInfo) => {
      try {
        const tab = await chrome.tabs.get(activeInfo.tabId);
        if (tab?.url) {
          await tracker.recordFocus(tab.id!, {
            url: tab.url,
            title: tab.title,
            incognito: tab.incognito,
          });
        }
      } catch {
        // Tab may have closed before get returns
      }
    });

    // 3. Tab updates (SPA URL updates, navigation, loading complete)
    chrome.tabs.onUpdated.addListener(async (tabId, changeInfo, tab) => {
      if (changeInfo.url) {
        await tracker.handleNavigation({
          url: changeInfo.url,
          title: tab.title,
          incognito: tab.incognito,
        });

        if (tab.active) {
          await tracker.recordFocus(tabId, {
            url: changeInfo.url,
            title: tab.title,
            incognito: tab.incognito,
          });

          // Request snippet extraction if allowed and non-incognito
          if (!tab.incognito && !tracker.isBlocked(changeInfo.url, tab.incognito)) {
            try {
              chrome.tabs.sendMessage(
                tabId,
                { type: "EXTRACT_PAGE_CONTEXT" },
                (response) => {
                  if (chrome.runtime.lastError) return;
                  if (response?.snippet) {
                    tracker.recordFocus(tabId, {
                      url: changeInfo.url!,
                      title: tab.title,
                      snippet: response.snippet,
                      incognito: tab.incognito,
                    });
                  }
                }
              );
            } catch {
              // Content script may not be loaded yet
            }
          }
        }
      }

      if (changeInfo.status === "complete" && tab.url && tab.active) {
        await tracker.recordFocus(tabId, {
          url: tab.url,
          title: tab.title,
          incognito: tab.incognito,
        });

        // Block DOM extraction BEFORE sending EXTRACT_PAGE_CONTEXT
        if (!tab.incognito && !tracker.isBlocked(tab.url, tab.incognito)) {
          try {
            chrome.tabs.sendMessage(
              tabId,
              { type: "EXTRACT_PAGE_CONTEXT" },
              (response) => {
                if (chrome.runtime.lastError) return;
                if (response?.snippet) {
                  tracker.recordFocus(tabId, {
                    url: tab.url!,
                    title: tab.title,
                    snippet: response.snippet,
                    incognito: tab.incognito,
                  });
                }
              }
            );
          } catch {
            // Content script may not be present
          }
        }
      }
    });

    // 4. Tab removed
    chrome.tabs.onRemoved.addListener(async (tabId) => {
      await tracker.recordUnload(tabId);
    });

    // 5. Window focus change
    if (chrome.windows?.onFocusChanged) {
      chrome.windows.onFocusChanged.addListener(async (windowId) => {
        if (windowId === chrome.windows.WINDOW_ID_NONE) {
          // Chrome lost OS focus: blur all active tabs
          const tabs = await chrome.tabs.query({ active: true });
          for (const t of tabs) {
            if (t.id) await tracker.recordBlur(t.id);
          }
        } else {
          // Chrome regained focus: focus active tab
          const tabs = await chrome.tabs.query({ active: true, windowId });
          for (const t of tabs) {
            if (t.id && t.url) {
              await tracker.recordFocus(t.id, {
                url: t.url,
                title: t.title,
                incognito: t.incognito,
              });
            }
          }
        }
      });
    }

    // 6. Alarms for dwell tick & periodic flush
    if (chrome.alarms) {
      chrome.alarms.create("pime_tick", { periodInMinutes: 0.1 }); // ~6s
      chrome.alarms.create("pime_flush", { periodInMinutes: 1.0 });

      chrome.alarms.onAlarm.addListener(async (alarm) => {
        if (alarm.name === "pime_tick") {
          await tracker.tick();
        } else if (alarm.name === "pime_flush") {
          const stored = await chrome.storage.local.get("pime_options");
          const opts: PimeStorageOptions = stored.pime_options || {};
          await queue.flush(globalThis.fetch, {
            brainUrl: opts.brainUrl,
            authToken: opts.authToken,
          });
        }
      });
    }

    // 7. Messages from content script & options page
    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message?.type === "AI_CHAT_TURNS") {
        const isIncognito = Boolean(_sender?.tab?.incognito || message.payload?.incognito);
        tracker.handleAiChatTurns({
          ...message.payload,
          incognito: isIncognito,
        }).then(() => {
          sendResponse({ ok: true });
        });
        return true; // async sendResponse
      }

      if (message?.type === "FLUSH_QUEUE") {
        chrome.storage.local.get("pime_options").then((stored) => {
          const opts: PimeStorageOptions = stored.pime_options || {};
          queue.flush(globalThis.fetch, {
            brainUrl: opts.brainUrl,
            authToken: opts.authToken,
          }).then((res) => {
            sendResponse(res);
          });
        });
        return true;
      }

      return false;
    });
  });
}
