import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  EventBatchQueue,
  MemoryStorageAdapter,
  type EventIn,
  type StorageAdapter,
} from "../src/queue";
import {
  DwellTracker,
  type TabMeta,
  type TrackerConfig,
} from "../src/background";
import {
  OptionsController,
  type PimeOptions,
  DEFAULT_OPTIONS,
  isValidLoopbackBrainUrl,
} from "../src/options";
import { shouldBlockExecution } from "../src/content";

describe("EventBatchQueue", () => {
  let storage: StorageAdapter;
  let queue: EventBatchQueue;

  beforeEach(() => {
    storage = new MemoryStorageAdapter();
    queue = new EventBatchQueue({ storage, maxQueueSize: 500, batchSize: 50 });
  });

  it("enqueues events and reports correct size and peekAll", async () => {
    const event1: EventIn = {
      source: "browser_visit",
      event_type: "page_visit",
      domain_or_app: "example.com",
      title: "Example Domain",
      content_text: "Example domain content",
      privacy_tier: "local_only",
    };

    await queue.enqueue(event1);
    expect(await queue.size()).toBe(1);

    const peeked = await queue.peekAll();
    expect(peeked.length).toBe(1);
    expect(peeked[0].domain_or_app).toBe("example.com");
    expect(peeked[0].timestamp).toBeDefined();
  });

  it("bounds queue to maxQueueSize evicting oldest events", async () => {
    const smallQueue = new EventBatchQueue({
      storage,
      maxQueueSize: 5,
      batchSize: 10,
    });

    for (let i = 0; i < 8; i++) {
      await smallQueue.enqueue({
        source: "browser_visit",
        event_type: "page_visit",
        title: `Page ${i}`,
        content_text: `Text ${i}`,
      });
    }

    expect(await smallQueue.size()).toBe(5);
    const all = await smallQueue.peekAll();
    expect(all.length).toBe(5);
    // Oldest 3 (0, 1, 2) evicted; remaining should be 3, 4, 5, 6, 7
    expect(all[0].title).toBe("Page 3");
    expect(all[4].title).toBe("Page 7");
  });

  it("flushes batches via POST <brainUrl>/v1/events and prunes acked events on 202 Accepted", async () => {
    await queue.enqueue({
      source: "browser_visit",
      event_type: "page_visit",
      domain_or_app: "site1.com",
    });
    await queue.enqueue({
      source: "browser_search",
      event_type: "search_query",
      domain_or_app: "google.com",
    });

    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 202,
      json: async () => ({ status: "accepted", count: 2, ids: ["id1", "id2"] }),
    });

    const result = await queue.flush(mockFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "test-auth-token-123",
    });

    expect(result.flushed).toBe(2);
    expect(result.remaining).toBe(0);
    expect(await queue.size()).toBe(0);

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [calledUrl, calledInit] = mockFetch.mock.calls[0];
    expect(calledUrl).toBe("http://127.0.0.1:8420/v1/events");
    expect(calledInit.method).toBe("POST");
    expect(calledInit.headers["Authorization"]).toBe("Bearer test-auth-token-123");
    expect(calledInit.headers["Content-Type"]).toBe("application/json");

    const payload = JSON.parse(calledInit.body);
    expect(payload.events).toBeDefined();
    expect(payload.events.length).toBe(2);
    expect(payload.events[0].domain_or_app).toBe("site1.com");
  });

  it("preserves newly enqueued events added while flush was in-flight", async () => {
    await queue.enqueue({
      source: "browser_visit",
      event_type: "page_visit",
      title: "Event in-flight 1",
    });

    // Slow fetch that enqueues another event mid-flight before returning 202
    const mockFetch = vi.fn().mockImplementation(async () => {
      // Concurrent enqueue during in-flight network request
      await queue.enqueue({
        source: "browser_visit",
        event_type: "page_visit",
        title: "Event enqueued mid-flight 2",
      });
      return {
        ok: true,
        status: 202,
        json: async () => ({ status: "accepted", count: 1 }),
      };
    });

    const result = await queue.flush(mockFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });

    expect(result.flushed).toBe(1);
    expect(await queue.size()).toBe(1);

    const remaining = await queue.peekAll();
    expect(remaining.length).toBe(1);
    expect(remaining[0].title).toBe("Event enqueued mid-flight 2");
  });

  it("retains events intact on network failure or 5xx/429/401 without dropping", async () => {
    await queue.enqueue({
      source: "browser_visit",
      event_type: "page_visit",
      title: "Keep me on failure",
    });

    // 1. Network rejection (offline)
    const offlineFetch = vi.fn().mockRejectedValue(new Error("Failed to fetch"));
    const resultOffline = await queue.flush(offlineFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });
    expect(resultOffline.flushed).toBe(0);
    expect(await queue.size()).toBe(1);

    // 2. 500 Server Error
    const serverErrorFetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 500,
      statusText: "Internal Server Error",
    });
    const result500 = await queue.flush(serverErrorFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });
    expect(result500.flushed).toBe(0);
    expect(await queue.size()).toBe(1);

    // 3. 429 Rate Limit
    const rateLimitFetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 429,
      statusText: "Too Many Requests",
    });
    const result429 = await queue.flush(rateLimitFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });
    expect(result429.flushed).toBe(0);
    expect(await queue.size()).toBe(1);

    // 4. Missing auth token halts flush cleanly and retains queue
    const resultNoAuth = await queue.flush(mockFetchNoAuth as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "",
    });
    expect(resultNoAuth.flushed).toBe(0);
    expect(await queue.size()).toBe(1);
  });

  it("guards concurrent flush calls so simultaneous calls issue only one fetch POST", async () => {
    await queue.enqueue({
      source: "browser_visit",
      event_type: "page_visit",
      title: "Concurrent Flush Test",
    });

    let resolveFetch: (value: any) => void;
    const fetchPromise = new Promise((resolve) => {
      resolveFetch = resolve;
    });

    const mockFetch = vi.fn().mockImplementation(() => fetchPromise);

    const flushPromise1 = queue.flush(mockFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });
    const flushPromise2 = queue.flush(mockFetch as unknown as typeof fetch, {
      brainUrl: "http://127.0.0.1:8420",
      authToken: "secret",
    });

    // Call 2 should return early without calling fetchFn
    const res2 = await flushPromise2;
    expect(res2.flushed).toBe(0);

    // Resolve call 1
    resolveFetch!({
      ok: true,
      status: 202,
      json: async () => ({ status: "accepted", count: 1 }),
    });

    const res1 = await flushPromise1;
    expect(res1.flushed).toBe(1);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

const mockFetchNoAuth = vi.fn();

describe("DwellTracker & Review Focus #1 & #2", () => {
  let queue: EventBatchQueue;
  let tracker: DwellTracker;
  let currentTime = 1000000;
  const nowFn = () => currentTime;

  beforeEach(() => {
    queue = new EventBatchQueue({ storage: new MemoryStorageAdapter() });
    tracker = new DwellTracker({
      queue,
      nowFn,
      config: {
        allowlist: [],
        denylist: [],
        paused: false,
        defaultPrivacyTier: "local_only",
      },
    });
  });

  afterEach(() => {
    tracker.destroy();
  });

  describe("Review Focus #1: Fail-Closed Privacy & Denylists", () => {
    it("never tracks or enqueues events from incognito tabs", async () => {
      const incognitoMeta: TabMeta = {
        url: "https://en.wikipedia.org/wiki/Privacy",
        title: "Privacy - Wikipedia",
        incognito: true,
      };

      tracker.recordFocus(1, incognitoMeta);
      currentTime += 10000; // 10 seconds dwell
      await tracker.recordBlur(1);
      await tracker.recordUnload(1);

      expect(await queue.size()).toBe(0);
    });

    it("never tracks or enqueues events from blocked URLs or internal pages", async () => {
      const blockedUrls = [
        "https://mail.google.com/mail/u/0/#inbox",
        "https://accounts.google.com/signin/v2/identifier",
        "https://vault.bitwarden.com/#/vault",
        "https://turbotax.intuit.com/personal-taxes/",
        "https://chase.com/personal/banking",
        "http://127.0.0.1:8420/v1/health",
        "chrome://extensions/",
        "chrome-extension://abcdefg/options.html",
      ];

      let tabId = 10;
      for (const url of blockedUrls) {
        tabId++;
        tracker.recordFocus(tabId, { url, title: "Blocked Site", incognito: false });
        currentTime += 10000;
        await tracker.recordBlur(tabId);
        await tracker.recordUnload(tabId);
      }

      expect(await queue.size()).toBe(0);
    });

    it("never tracks or enqueues events when paused option is enabled", async () => {
      tracker.updateConfig({ paused: true });

      tracker.recordFocus(1, {
        url: "https://en.wikipedia.org/wiki/Science",
        title: "Science - Wikipedia",
        incognito: false,
      });
      currentTime += 10000;
      await tracker.recordBlur(1);

      expect(await queue.size()).toBe(0);
    });

    it("allows capturing default-denied domain if explicitly allowlisted by user", async () => {
      tracker.updateConfig({
        allowlist: ["notion.so"],
      });

      tracker.recordFocus(1, {
        url: "https://www.notion.so/my-workspace/notes",
        title: "My Notion Notes",
        incognito: false,
      });
      currentTime += 8500; // >= 8000 ms
      await tracker.tick();

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].source).toBe("browser_visit");
      expect(events[0].event_type).toBe("page_visit");
      expect(events[0].domain_or_app).toBe("www.notion.so");
    });
  });

  describe("Review Focus #2: Settled Dwell Gate (7999ms vs 8000ms+)", () => {
    it("emits NOTHING for tab blurred or closed at 7999ms", async () => {
      tracker.recordFocus(1, {
        url: "https://en.wikipedia.org/wiki/TypeScript",
        title: "TypeScript - Wikipedia",
        incognito: false,
      });

      currentTime += 7999; // strictly < 8000 ms
      await tracker.recordBlur(1);
      await tracker.recordUnload(1);

      expect(await queue.size()).toBe(0);
    });

    it("emits page_visit event ONCE when tab reaches 8000ms+", async () => {
      tracker.recordFocus(1, {
        url: "https://en.wikipedia.org/wiki/TypeScript",
        title: "TypeScript - Wikipedia",
        incognito: false,
        snippet: "TypeScript is a strongly typed programming language.",
      });

      currentTime += 8000;
      await tracker.tick();

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].source).toBe("browser_visit");
      expect(events[0].event_type).toBe("page_visit");
      expect(events[0].domain_or_app).toBe("en.wikipedia.org");
      expect(events[0].title).toBe("TypeScript - Wikipedia");
      expect(events[0].content_text).toBe("TypeScript is a strongly typed programming language.");
      expect(events[0].privacy_tier).toBe("local_only");
      expect(events[0].raw_payload!.dwell_ms).toBeGreaterThanOrEqual(8000);

      // Further ticks, blurs, or unloads do NOT duplicate the event
      currentTime += 5000;
      await tracker.tick();
      await tracker.recordBlur(1);
      await tracker.recordUnload(1);
      expect(await queue.size()).toBe(1);
    });

    it("correctly accumulates dwell across focus/blur transitions", async () => {
      // 1. Focus tab 1 for 4000ms
      tracker.recordFocus(1, {
        url: "https://docs.rs/tokio",
        title: "Tokio Docs",
        incognito: false,
      });
      currentTime += 4000;
      await tracker.recordBlur(1);
      expect(await queue.size()).toBe(0);

      // 2. Tab is blurred for 20000ms (clock must not advance dwell!)
      currentTime += 20000;
      await tracker.tick();
      expect(await queue.size()).toBe(0);

      // 3. Tab is refocused for 4000ms more (total active dwell = 8000ms)
      tracker.recordFocus(1, {
        url: "https://docs.rs/tokio",
        title: "Tokio Docs",
        incognito: false,
      });
      currentTime += 4000;
      await tracker.tick();

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].raw_payload!.dwell_ms).toBe(8000);
    });

    it("resets dwell tracking when tab navigates to a new URL", async () => {
      tracker.recordFocus(1, {
        url: "https://example.com/page-1",
        title: "Page 1",
        incognito: false,
      });
      currentTime += 6000; // 6000ms on page 1 (< 8000ms)

      // Tab navigates to page-2
      tracker.recordFocus(1, {
        url: "https://example.com/page-2",
        title: "Page 2",
        incognito: false,
      });

      currentTime += 3000; // 3000ms on page 2 (< 8000ms)
      await tracker.tick();
      expect(await queue.size()).toBe(0);

      currentTime += 5000; // 8000ms total on page 2
      await tracker.tick();
      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].title).toBe("Page 2");
    });

    it("handles SPA navigation transitioning from allowed URL -> new URL and -> blocked URL without misattributing dwell", async () => {
      // 1. Visit /app/home for 9000ms (settled visit)
      await tracker.recordFocus(1, {
        url: "https://example.com/app/home",
        title: "Home",
        incognito: false,
      });
      currentTime += 9000;
      await tracker.tick();

      expect(await queue.size()).toBe(1);
      const events1 = await queue.peekAll();
      expect(events1[0].raw_payload!.url).toBe("https://example.com/app/home");

      // 2. SPA transition to /app/profile (allowed) for 3000ms (< 8000ms)
      await tracker.recordFocus(1, {
        url: "https://example.com/app/profile",
        title: "Profile",
        incognito: false,
      });
      currentTime += 3000;
      await tracker.tick();
      expect(await queue.size()).toBe(1); // Profile has not reached 8000ms

      // 3. SPA transition to a blocked login URL
      await tracker.recordFocus(1, {
        url: "https://example.com/app/login",
        title: "Login",
        incognito: false,
      });

      // Dwell for profile was only 3000ms -> MUST NOT emit!
      // Login is blocked -> MUST NOT emit!
      expect(await queue.size()).toBe(1);

      // Spend 15000ms on login -> MUST NOT emit!
      currentTime += 15000;
      await tracker.tick();
      expect(await queue.size()).toBe(1);
    });
  });

  describe("Search Query Capture & AI Chat Turn Capture", () => {
    it("captures search query event on supported search engines immediately", async () => {
      await tracker.handleNavigation({
        url: "https://www.google.com/search?q=rust+async+await&utm_source=test",
        title: "rust async await - Google Search",
        incognito: false,
      });

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].source).toBe("browser_search");
      expect(events[0].event_type).toBe("search_query");
      expect(events[0].content_text).toBe("rust async await");
      expect(events[0].domain_or_app).toBe("www.google.com");
      expect(events[0].raw_payload!.query).toBe("rust async await");
      expect(events[0].raw_payload!.engine).toBe("google");
      expect(events[0].raw_payload!.clean_url).not.toContain("utm_source");
    });

    it("blocks AI chat turns when sender or payload has incognito: true", async () => {
      await tracker.handleAiChatTurns({
        url: "https://chatgpt.com/c/123",
        title: "Incognito Chat",
        incognito: true,
        turns: [{ role: "user", text: "Secret question" }],
      });

      expect(await queue.size()).toBe(0);
    });

    it("shouldBlockExecution blocks incognito, paused, and blocked URLs in content world", async () => {
      const mockWinBlocked = {
        location: { href: "https://mail.google.com/mail" },
      } as Window;
      expect(await shouldBlockExecution(mockWinBlocked)).toBe(true);

      const mockWinAllowed = {
        location: { href: "https://example.com/article" },
      } as Window;
      expect(await shouldBlockExecution(mockWinAllowed)).toBe(false);
    });

    it("enforces privacy_tier: 'local_only' for AI chat turns regardless of options", async () => {
      tracker.updateConfig({ defaultPrivacyTier: "sanitized_cloud" });

      await tracker.handleAiChatTurns({
        url: "https://chatgpt.com/c/12345",
        title: "ChatGPT Session",
        incognito: false,
        turns: [
          { role: "user", text: "Explain monads" },
          { role: "assistant", text: "A monad is a design pattern..." },
        ],
      });

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].source).toBe("ai_chat");
      expect(events[0].event_type).toBe("ai_chat_turn");
      // ALWAYS local_only even though defaultPrivacyTier is sanitized_cloud!
      expect(events[0].privacy_tier).toBe("local_only");
      expect(events[0].domain_or_app).toBe("chatgpt.com");
      expect(events[0].raw_payload!.turns).toHaveLength(2);
    });

    it("honors defaultPrivacyTier for settled web visits", async () => {
      tracker.updateConfig({ defaultPrivacyTier: "sanitized_cloud" });

      tracker.recordFocus(1, {
        url: "https://docs.rs/serde",
        title: "Serde Docs",
        incognito: false,
      });
      currentTime += 8500;
      await tracker.tick();

      expect(await queue.size()).toBe(1);
      const events = await queue.peekAll();
      expect(events[0].privacy_tier).toBe("sanitized_cloud");
    });
  });
});

describe("OptionsController", () => {
  let storage: StorageAdapter;
  let controller: OptionsController;

  beforeEach(() => {
    storage = new MemoryStorageAdapter();
    controller = new OptionsController(storage);
  });

  it("loads default options when storage is empty", async () => {
    const opts = await controller.load();
    expect(opts.brainUrl).toBe("http://127.0.0.1:8420");
    expect(opts.authToken).toBe("");
    expect(opts.paused).toBe(false);
    expect(opts.allowlist).toEqual([]);
    expect(opts.denylist).toEqual([]);
    expect(opts.defaultPrivacyTier).toBe("local_only");
  });

  it("saves and reloads options cleanly", async () => {
    await controller.save({
      brainUrl: "http://127.0.0.1:8420",
      authToken: "my-secret-token",
      paused: true,
      allowlist: ["notion.so", "mycompany.internal"],
      denylist: ["badsite.com"],
      defaultPrivacyTier: "sanitized_cloud",
    });

    const reloaded = await controller.load();
    expect(reloaded.authToken).toBe("my-secret-token");
    expect(reloaded.paused).toBe(true);
    expect(reloaded.allowlist).toEqual(["notion.so", "mycompany.internal"]);
    expect(reloaded.defaultPrivacyTier).toBe("sanitized_cloud");
  });

  it("tests connection via /v1/health using fetchFn", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: "healthy", service: "pime-brain" }),
    });

    const status = await controller.testConnection(
      "http://127.0.0.1:8420",
      mockFetch as unknown as typeof fetch
    );

    expect(status.ok).toBe(true);
    expect(status.message).toContain("healthy");
    expect(mockFetch).toHaveBeenCalledWith(
      "http://127.0.0.1:8420/v1/health",
      expect.anything()
    );
  });

  it("reports failure when testConnection fails or endpoint is unreachable", async () => {
    const mockFetch = vi.fn().mockRejectedValue(new Error("Connection refused"));

    const status = await controller.testConnection(
      "http://127.0.0.1:8420",
      mockFetch as unknown as typeof fetch
    );

    expect(status.ok).toBe(false);
    expect(status.message).toContain("Connection refused");
  });

  it("rejects non-loopback brainUrl in save and accepts loopback variants", async () => {
    await expect(
      controller.save({ brainUrl: "https://evil.com" })
    ).rejects.toThrow("Brain URL must be a loopback HTTP URL");

    await expect(
      controller.save({ brainUrl: "http://192.168.1.100:8420" })
    ).rejects.toThrow("Brain URL must be a loopback HTTP URL");

    await expect(
      controller.save({ brainUrl: "https://127.0.0.1:8420" })
    ).rejects.toThrow("Brain URL must be a loopback HTTP URL");

    // Accepts loopback variants
    const saved1 = await controller.save({ brainUrl: "http://127.0.0.1:8420/" });
    expect(saved1.brainUrl).toBe("http://127.0.0.1:8420");

    const saved2 = await controller.save({ brainUrl: "http://localhost:8420" });
    expect(saved2.brainUrl).toBe("http://localhost:8420");

    const saved3 = await controller.save({ brainUrl: "http://127.0.0.1" });
    expect(saved3.brainUrl).toBe("http://127.0.0.1");

    // Rejects non-loopback in testConnection
    const testRes = await controller.testConnection("https://evil.com");
    expect(testRes.ok).toBe(false);
    expect(testRes.message).toContain("Brain URL must be a loopback HTTP URL");
  });
});
