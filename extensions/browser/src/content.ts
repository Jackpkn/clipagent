/**
 * PIME Chrome Extension Content Script.
 * Extracts sanitized readable article/page snippets on request,
 * and monitors AI conversation turns on ChatGPT, Claude, and Gemini with debounced MutationObserver.
 * Enforces client-side denylists, incognito context checks, and paused capture guards
 * so sensitive or incognito DOM is never extracted or observed.
 */

import { extractReadableSnippet, extractAiChatTurn, type ChatTurn } from "./extractors";
import { isUrlBlocked } from "./privacy";

export async function shouldBlockExecution(win: Window = globalThis.window): Promise<boolean> {
  // 1. Incognito guard
  if (typeof chrome !== "undefined" && chrome.extension?.inIncognitoContext) {
    return true;
  }

  const href = win?.location?.href || "";
  if (!href) return true;

  // 2. Check storage options if chrome.storage is available
  if (typeof chrome !== "undefined" && chrome?.storage?.local) {
    try {
      const stored = await chrome.storage.local.get("pime_options");
      const opts = stored?.pime_options || {};
      if (opts.paused) return true;
      if (isUrlBlocked(href, { allowlist: opts.allowlist, denylist: opts.denylist })) {
        return true;
      }
      return false;
    } catch {
      // Fallback to default denylist check
    }
  }

  // Fallback: check against default privacy rules
  return isUrlBlocked(href);
}

export function initContentScript(
  doc: Document = globalThis.document,
  win: Window = globalThis.window
): void {
  if (!doc || !win) return;

  // Guard incognito immediately
  if (typeof chrome !== "undefined" && chrome.extension?.inIncognitoContext) {
    return;
  }

  // 1. Listen for background page context requests
  if (typeof chrome !== "undefined" && chrome?.runtime?.onMessage) {
    chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
      if (message?.type === "EXTRACT_PAGE_CONTEXT") {
        shouldBlockExecution(win).then((blocked) => {
          if (blocked) {
            sendResponse({ snippet: "" });
            return;
          }
          try {
            const snippet = extractReadableSnippet(doc);
            sendResponse({ snippet });
          } catch {
            sendResponse({ snippet: "" });
          }
        });
        return true; // async sendResponse
      }
      return false;
    });
  }

  // 2. Proactive AI Chat Turn Observer
  const host = win.location?.hostname || "";
  const isAiHost =
    host.includes("chatgpt.com") ||
    host.includes("openai.com") ||
    host.includes("claude.ai") ||
    host.includes("gemini.google.com");

  if (!isAiHost) return;

  // Check if blocked before attaching observer
  shouldBlockExecution(win).then((blocked) => {
    if (blocked) return;

    let lastSentTurnCount = 0;
    let lastSentLastTurnText = "";
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;

    async function scanAndReportAiTurns(): Promise<void> {
      if (await shouldBlockExecution(win)) return;

      try {
        const result = extractAiChatTurn(win.location.href, doc);
        if (!result || result.length === 0) return;

        const currentTurns: ChatTurn[] = result.turns || [...result];
        const count = currentTurns.length;
        const lastText = currentTurns[count - 1]?.text || "";

        // Only notify background if new turns or updated text
        if (count !== lastSentTurnCount || lastText !== lastSentLastTurnText) {
          lastSentTurnCount = count;
          lastSentLastTurnText = lastText;

          if (typeof chrome !== "undefined" && chrome?.runtime?.sendMessage) {
            chrome.runtime.sendMessage({
              type: "AI_CHAT_TURNS",
              payload: {
                url: win.location.href,
                title: doc.title,
                turns: currentTurns,
                incognito: Boolean(chrome.extension?.inIncognitoContext),
              },
            });
          }
        }
      } catch {
        // Ignore extraction errors on dynamic / changing DOM
      }
    }

    // Initial scan after document loads
    setTimeout(scanAndReportAiTurns, 1000);

    // Debounced MutationObserver for live streaming chats
    if (typeof MutationObserver !== "undefined" && doc.body) {
      const observer = new MutationObserver(() => {
        if (debounceTimer) clearTimeout(debounceTimer);
        debounceTimer = setTimeout(scanAndReportAiTurns, 1500);
      });

      observer.observe(doc.body, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    }
  });
}

if (typeof window !== "undefined" && typeof document !== "undefined") {
  initContentScript(document, window);
}
