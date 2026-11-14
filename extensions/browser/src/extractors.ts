/**
 * PIME Chrome Extension DOM Extractors.
 * Extracts sanitized readable article/page snippets and AI conversation turns.
 */

import { scrubSnippet } from "./privacy";

export interface ChatTurn {
  role: "user" | "assistant";
  text: string;
}

export interface AiChatTurnResult extends Array<ChatTurn> {
  host: string;
  turns: ChatTurn[];
  user: string;
  assistant: string;
}

const STRIP_SELECTORS = [
  "script",
  "style",
  "nav",
  "aside",
  "footer",
  "noscript",
  "iframe",
  "svg",
  '[aria-hidden="true"]',
  'input[type="password"]',
  'input[type="hidden"]',
  'input[autocomplete*="cc-"]',
  'input[name*="card" i]',
  'input[name*="password" i]',
  'input[name*="cvv" i]',
];

/**
 * Extracts a clean readable text snippet from a DOM Document, stripping boilerplate,
 * navigation, scripts, and sensitive form fields, and redacting secrets/PII.
 *
 * @param doc The Document object to extract text from.
 * @param maxLength Maximum length of the returned snippet (default 4000).
 * @returns Clean, scrubbed, length-capped string.
 */
export function extractReadableSnippet(doc: Document, maxLength = 4000): string {
  if (!doc) {
    return "";
  }

  // Clone root element so we do not mutate the live DOM
  const root = doc.body || doc.documentElement;
  if (!root) {
    return "";
  }

  const clone = root.cloneNode(true) as HTMLElement;

  // Remove unwanted elements
  for (const selector of STRIP_SELECTORS) {
    const els = clone.querySelectorAll(selector);
    els.forEach((el) => el.remove());
  }

  // Look for primary content container
  const primaryEl =
    clone.querySelector("article") ||
    clone.querySelector("main") ||
    clone.querySelector('[role="main"]') ||
    clone;

  // Extract raw text
  const rawText = primaryEl.textContent || "";

  // Normalize whitespace: collapse consecutive whitespace/newlines
  const normalized = rawText
    .replace(/[ \t]+/g, " ")
    .replace(/\n\s*\n\s*\n+/g, "\n\n")
    .trim();

  // Apply secret scrubbing and length bounding
  return scrubSnippet(normalized, maxLength);
}

/**
 * Extracts normalized conversation turns from supported AI chat interfaces
 * (chatgpt.com, claude.ai, gemini.google.com).
 *
 * @param urlOrHost The page URL or hostname.
 * @param doc The Document object of the chat interface.
 * @returns An array of scrubbed ChatTurn objects with attached metadata, or null if absent/unsupported.
 */
export function extractAiChatTurn(
  urlOrHost: string,
  doc: Document
): AiChatTurnResult | null {
  if (!urlOrHost || !doc) {
    return null;
  }

  let host = urlOrHost.toLowerCase().trim();
  if (host.includes("://")) {
    try {
      host = new URL(urlOrHost).hostname.toLowerCase();
    } catch {
      host = host.split("://")[1].split("/")[0].split(":")[0];
    }
  } else {
    host = host.split("/")[0].split(":")[0];
  }

  // Identify provider
  const isChatGPT =
    host === "chatgpt.com" ||
    host.endsWith(".chatgpt.com") ||
    host === "chat.openai.com";

  const isClaude = host === "claude.ai" || host.endsWith(".claude.ai");

  const isGemini =
    host === "gemini.google.com" ||
    (host.includes("google.") && doc.querySelector("user-query, model-response") !== null);

  if (!isChatGPT && !isClaude && !isGemini) {
    return null;
  }

  const turns: ChatTurn[] = [];

  if (isChatGPT) {
    // 1. ChatGPT: check elements with [data-message-author-role]
    const roleNodes = doc.querySelectorAll("[data-message-author-role]");
    if (roleNodes.length > 0) {
      roleNodes.forEach((node) => {
        const roleAttr = node.getAttribute("data-message-author-role")?.toLowerCase();
        if (roleAttr === "user" || roleAttr === "assistant") {
          const text = scrubSnippet((node.textContent || "").trim());
          if (text) {
            turns.push({ role: roleAttr, text });
          }
        }
      });
    } else {
      // Fallback: conversation turns container
      const turnNodes = doc.querySelectorAll('[data-testid^="conversation-turn-"]');
      turnNodes.forEach((node) => {
        const userEl = node.querySelector('[data-message-author-role="user"]');
        const asstEl = node.querySelector('[data-message-author-role="assistant"]');
        if (userEl) {
          const text = scrubSnippet((userEl.textContent || "").trim());
          if (text) turns.push({ role: "user", text });
        }
        if (asstEl) {
          const text = scrubSnippet((asstEl.textContent || "").trim());
          if (text) turns.push({ role: "assistant", text });
        }
      });
    }
  } else if (isClaude) {
    // 2. Claude: user messages vs claude messages
    const messageNodes = doc.querySelectorAll(
      ".font-user-message, [data-testid='user-message'], .font-claude-message, .claude-message"
    );

    messageNodes.forEach((node) => {
      const isUser =
        node.classList.contains("font-user-message") ||
        node.getAttribute("data-testid") === "user-message";
      const isAssistant =
        node.classList.contains("font-claude-message") ||
        node.classList.contains("claude-message");

      const role: "user" | "assistant" = isUser ? "user" : isAssistant ? "assistant" : "user";
      const text = scrubSnippet((node.textContent || "").trim());
      if (text) {
        turns.push({ role, text });
      }
    });
  } else if (isGemini) {
    // 3. Gemini: user-query vs model-response
    const geminiNodes = doc.querySelectorAll("user-query, model-response");
    geminiNodes.forEach((node) => {
      const tagName = node.tagName.toLowerCase();
      const role: "user" | "assistant" = tagName === "user-query" ? "user" : "assistant";
      const contentEl =
        node.querySelector(".query-content, .response-content, .query-text, .response-text") ||
        node;
      const text = scrubSnippet((contentEl.textContent || "").trim());
      if (text) {
        turns.push({ role, text });
      }
    });
  }

  if (turns.length === 0) {
    return null;
  }

  // Create an Array that also has metadata properties attached
  const userText = turns
    .filter((t) => t.role === "user")
    .map((t) => t.text)
    .join("\n");
  const assistantText = turns
    .filter((t) => t.role === "assistant")
    .map((t) => t.text)
    .join("\n");

  const result = Object.assign([...turns], {
    host,
    turns,
    user: userText,
    assistant: assistantText,
  }) as AiChatTurnResult;

  return result;
}
