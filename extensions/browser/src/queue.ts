/**
 * PIME Chrome Extension Offline Event Batch Queue.
 * Backed by an injectable storage adapter (defaults to chrome.storage.local),
 * bounds max queue size to prevent quota exhaustion, and serializes storage operations
 * so concurrent writes and in-flight network retries never drop events.
 */

export interface EventIn {
  source: string;
  event_type: string;
  timestamp?: string;
  domain_or_app?: string;
  title?: string;
  content_text?: string;
  raw_payload?: Record<string, any>;
  privacy_tier?: "local_only" | "sanitized_cloud" | "public";
}

export interface QueuedItem {
  id: string;
  event: EventIn;
  enqueuedAt: number;
}

export interface StorageAdapter {
  get(keys?: string | string[] | Record<string, any> | null): Promise<Record<string, any>>;
  set(items: Record<string, any>): Promise<void>;
  remove(keys: string | string[]): Promise<void>;
}

export class MemoryStorageAdapter implements StorageAdapter {
  private data = new Map<string, any>();

  async get(keys?: string | string[] | Record<string, any> | null): Promise<Record<string, any>> {
    const result: Record<string, any> = {};
    if (!keys) {
      for (const [k, v] of this.data.entries()) {
        result[k] = v;
      }
      return result;
    }
    if (typeof keys === "string") {
      if (this.data.has(keys)) {
        result[keys] = this.data.get(keys);
      }
      return result;
    }
    if (Array.isArray(keys)) {
      for (const k of keys) {
        if (this.data.has(k)) {
          result[k] = this.data.get(k);
        }
      }
      return result;
    }
    for (const [k, defaultVal] of Object.entries(keys)) {
      result[k] = this.data.has(k) ? this.data.get(k) : defaultVal;
    }
    return result;
  }

  async set(items: Record<string, any>): Promise<void> {
    for (const [k, v] of Object.entries(items)) {
      this.data.set(k, v);
    }
  }

  async remove(keys: string | string[]): Promise<void> {
    const arr = Array.isArray(keys) ? keys : [keys];
    for (const k of arr) {
      this.data.delete(k);
    }
  }
}

export class ChromeStorageAdapter implements StorageAdapter {
  async get(keys?: string | string[] | Record<string, any> | null): Promise<Record<string, any>> {
    if (typeof chrome !== "undefined" && chrome?.storage?.local) {
      return new Promise<Record<string, any>>((resolve) => {
        chrome.storage.local.get((keys as any) ?? null, (items) => {
          resolve(items || {});
        });
      });
    }
    return {};
  }

  async set(items: Record<string, any>): Promise<void> {
    if (typeof chrome !== "undefined" && chrome?.storage?.local) {
      return new Promise<void>((resolve) => {
        chrome.storage.local.set(items, () => {
          resolve();
        });
      });
    }
  }

  async remove(keys: string | string[]): Promise<void> {
    if (typeof chrome !== "undefined" && chrome?.storage?.local) {
      return new Promise<void>((resolve) => {
        chrome.storage.local.remove(keys as any, () => {
          resolve();
        });
      });
    }
  }
}

export interface QueueConfig {
  brainUrl?: string;
  authToken?: string;
  batchSize?: number;
}

export interface EventBatchQueueOptions {
  storage?: StorageAdapter;
  storageKey?: string;
  maxQueueSize?: number;
  batchSize?: number;
}

function generateId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2, 11)}`;
}

export class EventBatchQueue {
  private storage: StorageAdapter;
  private storageKey: string;
  private maxQueueSize: number;
  private defaultBatchSize: number;
  private mutex: Promise<void> = Promise.resolve();
  private isFlushing = false;

  constructor(options: EventBatchQueueOptions = {}) {
    this.storage =
      options.storage ||
      (typeof chrome !== "undefined" && chrome?.storage?.local
        ? new ChromeStorageAdapter()
        : new MemoryStorageAdapter());
    this.storageKey = options.storageKey || "pime_event_queue";
    this.maxQueueSize = options.maxQueueSize ?? 500;
    this.defaultBatchSize = options.batchSize ?? 50;
  }

  private runSerialized<T>(operation: () => Promise<T>): Promise<T> {
    const next = this.mutex.then(operation, operation);
    this.mutex = next.then(
      () => {},
      () => {}
    );
    return next;
  }

  private async loadItems(): Promise<QueuedItem[]> {
    const res = await this.storage.get(this.storageKey);
    const raw = res[this.storageKey];
    if (Array.isArray(raw)) {
      return raw as QueuedItem[];
    }
    return [];
  }

  private async saveItems(items: QueuedItem[]): Promise<void> {
    await this.storage.set({ [this.storageKey]: items });
  }

  /**
   * Enqueues one or more EventIn objects into persistent storage.
   * Evicts oldest events if total count exceeds maxQueueSize.
   */
  async enqueue(eventOrEvents: EventIn | EventIn[]): Promise<void> {
    const list = Array.isArray(eventOrEvents) ? eventOrEvents : [eventOrEvents];
    if (list.length === 0) return;

    return this.runSerialized(async () => {
      const existing = await this.loadItems();
      const now = Date.now();

      const newItems: QueuedItem[] = list.map((ev) => {
        const itemEvent: EventIn = {
          source: ev.source,
          event_type: ev.event_type,
          timestamp: ev.timestamp || new Date(now).toISOString(),
          domain_or_app: ev.domain_or_app || "",
          title: ev.title || "",
          content_text: ev.content_text || "",
          raw_payload: ev.raw_payload || {},
          privacy_tier: ev.privacy_tier || "local_only",
        };
        return {
          id: generateId(),
          event: itemEvent,
          enqueuedAt: now,
        };
      });

      let combined = existing.concat(newItems);
      if (combined.length > this.maxQueueSize) {
        combined = combined.slice(combined.length - this.maxQueueSize);
      }

      await this.saveItems(combined);
    });
  }

  /**
   * Returns current count of enqueued events.
   */
  async size(): Promise<number> {
    return this.runSerialized(async () => {
      const items = await this.loadItems();
      return items.length;
    });
  }

  /**
   * Peeks all queued events in FIFO order without removing them.
   */
  async peekAll(): Promise<EventIn[]> {
    return this.runSerialized(async () => {
      const items = await this.loadItems();
      return items.map((i) => i.event);
    });
  }

  /**
   * Sends queued events in batches to Brain POST /v1/events.
   * Prunes ONLY the successfully acked events on 2xx response.
   * Preserves newly enqueued items added while flush was in-flight.
   * Retains events intact on network failure, 401, 429, 5xx, or missing auth token.
   */
  async flush(
    fetchFn: typeof fetch = globalThis.fetch,
    config: QueueConfig = {}
  ): Promise<{ flushed: number; remaining: number }> {
    if (this.isFlushing) {
      const remainingCount = await this.size();
      return { flushed: 0, remaining: remainingCount };
    }

    this.isFlushing = true;
    try {
      const brainUrl = (config.brainUrl || "http://127.0.0.1:8420").replace(/\/+$/, "");
      const authToken = config.authToken || "";
      const batchLimit = config.batchSize ?? this.defaultBatchSize;

      if (!authToken || !authToken.trim()) {
        const remainingCount = await this.size();
        return { flushed: 0, remaining: remainingCount };
      }

      // Step 1: In serialized lock, inspect queue and snapshot the batch to flush
      let batchToFlush: QueuedItem[] = [];
      await this.runSerialized(async () => {
        const items = await this.loadItems();
        if (items.length > 0) {
          batchToFlush = items.slice(0, batchLimit);
        }
      });

      if (batchToFlush.length === 0) {
        return { flushed: 0, remaining: 0 };
      }

      const batchIds = new Set(batchToFlush.map((i) => i.id));
      const eventsPayload = batchToFlush.map((i) => i.event);

      // Step 2: Perform network fetch OUTSIDE the lock so concurrent enqueues are not blocked
      let success = false;
      try {
        const response = await fetchFn(`${brainUrl}/v1/events`, {
          method: "POST",
          headers: {
            "Authorization": `Bearer ${authToken.trim()}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ events: eventsPayload }),
        });

        if (response.ok && response.status >= 200 && response.status < 300) {
          success = true;
        }
      } catch {
        success = false;
      }

      // Step 3: In serialized lock, prune acked batch if successful, or retain on failure
      return await this.runSerialized(async () => {
        const currentItems = await this.loadItems();
        if (success) {
          const remaining = currentItems.filter((item) => !batchIds.has(item.id));
          await this.saveItems(remaining);
          return { flushed: batchToFlush.length, remaining: remaining.length };
        }
        return { flushed: 0, remaining: currentItems.length };
      });
    } finally {
      this.isFlushing = false;
    }
  }
}
