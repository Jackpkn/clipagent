/**
/**
 * PIME Chrome Extension Privacy Filter, URL Sanitizer, and Secret Scrubber.
 * Enforces client-side denylists, strips URL auth/tracking params, and masks sensitive secrets.
 */

export interface UrlFilterOptions {
  allowlist?: string[];
  denylist?: string[];
  blocklist?: string[];
}

export interface SanitizedSearchResult {
  /** Sanitized URL without tracking or auth parameters */
  cleanUrl: string;
  /** Alias for cleanUrl */
  sanitizedUrl: string;
  /** Hostname of the URL */
  domain: string;
  /** Extracted search query if from a supported search engine, otherwise null */
  searchQuery: string | null;
  /** Search engine name ('google', 'bing', 'duckduckgo', 'perplexity') or null */
  engine: string | null;
  /** Alias for searchQuery */
  query: string | null;
  /** Structured search metadata or null */
  search: {
    engine: string;
    query: string;
  } | null;
}

/**
 * Default patterns blocked by client-side privacy policy.
 * Covers non-HTTP protocols, internal networks, webmail, auth portals,
 * banking, health portals, and collaboration SaaS.
 */
export const DEFAULT_DENY_PATTERNS: string[] = [
  // Webmail & collaboration SaaS
  "mail.google.com",
  "docs.google.com",
  "sheets.google.com",
  "slides.google.com",
  "drive.google.com",
  "calendar.google.com",
  "slack.com",
  "app.slack.com",
  "discord.com",
  "notion.so",
  "outlook.live.com",
  "outlook.office.com",
  "outlook.office365.com",

  // Auth & Identity providers
  "accounts.google.com",
  "auth0.com",
  "okta.com",

  // Banking & Financial institutions
  "chase.com",
  "bankofamerica.com",
  "wellsfargo.com",
  "citi.com",
  "fidelity.com",
  "vanguard.com",
  "schwab.com",
  "paypal.com",
  "stripe.com",
  "venmo.com",
  "capitalone.com",

  // Medical & Health portals
  "mychart.org",
  "epic.com",
  "kp.org",

  // Localhost & RFC1918 Private IP ranges
  "localhost",
  "127.0.0.1",
  "0.0.0.0",
];

const BLOCKED_PROTOCOLS = new Set([
  "chrome:",
  "chrome-extension:",
  "about:",
  "file:",
  "data:",
  "javascript:",
  "view-source:",
  "blob:",
]);

const AUTH_PATH_REGEX = /\/(?:login|signin|sign_in|oauth|auth|sso|2fa|mfa)(?:[/?#]|$)/i;

/**
 * Checks if an IPv4 address string falls into RFC1918 or loopback ranges.
 */
function isPrivateOrLoopbackIpv4(ip: string): boolean {
  const parts = ip.split(".").map(Number);
  if (parts.length !== 4 || parts.some((p) => isNaN(p) || p < 0 || p > 255)) {
    return false;
  }
  const [b0, b1] = parts;
  // 127.0.0.0/8 (Loopback)
  if (b0 === 127) return true;
  // 0.0.0.0/8
  if (b0 === 0) return true;
  // 10.0.0.0/8 (RFC1918)
  if (b0 === 10) return true;
  // 172.16.0.0/12 (RFC1918)
  if (b0 === 172 && b1 >= 16 && b1 <= 31) return true;
  // 192.168.0.0/16 (RFC1918)
  if (b0 === 192 && b1 === 168) return true;
  // 169.254.0.0/16 (Link-local)
  if (b0 === 169 && b1 === 254) return true;

  return false;
}

/**
 * Checks if an IPv6 address string is loopback or unique local / link-local.
 */
function isPrivateOrLoopbackIpv6(host: string): boolean {
  const clean = host.replace(/^\[|\]$/g, "").toLowerCase();
  if (clean === "::1" || clean === "0:0:0:0:0:0:0:1") return true;
  if (clean.startsWith("fe80:") || clean.startsWith("fe80::")) return true; // Link-local
  if (clean.startsWith("fc00:") || clean.startsWith("fd") || clean.startsWith("fc")) return true; // Unique local
  return false;
}

/**
 * Checks if a hostname matches a given pattern (exact match or subdomain match).
 */
function matchesHostPattern(host: string, pattern: string): boolean {
  const cleanHost = host.toLowerCase().trim();
  const cleanPattern = pattern.toLowerCase().trim();

  if (!cleanPattern) return false;

  // Wildcard pattern (e.g. *.internal.corp)
  if (cleanPattern.startsWith("*.")) {
    const base = cleanPattern.slice(2);
    return cleanHost === base || cleanHost.endsWith("." + base);
  }

  // Exact match or subdomain
  return cleanHost === cleanPattern || cleanHost.endsWith("." + cleanPattern);
}

/**
 * Determines whether a URL is blocked from capture by Chrome extension privacy rules.
 *
 * @param url The raw URL to evaluate.
 * @param userAllowlistOrOptions Optional list of allowlisted domains, or an options object.
 * @param userDenylist Optional list of additional custom blocked patterns.
 * @returns true if URL must be dropped; false if allowed.
 */
export function isUrlBlocked(
  url: string,
  userAllowlistOrOptions?: string[] | UrlFilterOptions,
  userDenylist?: string[]
): boolean {
  if (!url || typeof url !== "string") {
    return true;
  }

  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return true; // Malformed URLs blocked for safety
  }

  // 1. Check protocol
  if (BLOCKED_PROTOCOLS.has(parsed.protocol)) {
    return true;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return true;
  }

  const hostname = parsed.hostname.toLowerCase();

  // Parse arguments into allowlist and customDenylist
  let allowlist: string[] = [];
  let customBlocklist: string[] = [];

  if (userDenylist && Array.isArray(userDenylist)) {
    customBlocklist.push(...userDenylist);
  }

  if (Array.isArray(userAllowlistOrOptions)) {
    if (userDenylist !== undefined) {
      // 3-arg call: (url, allowlist, denylist)
      allowlist = userAllowlistOrOptions;
    } else {
      // 2-arg call: (url, list)
      // Check whether items in list are intended to allow a default-blocked domain (e.g. notion.so)
      // or to block an otherwise-allowed domain.
      const matchesList = userAllowlistOrOptions.some((p) => matchesHostPattern(hostname, p));
      if (matchesList) {
        // If the URL matches a default deny pattern, the list acts as an allowlist override
        const matchesDefault = DEFAULT_DENY_PATTERNS.some((p) => matchesHostPattern(hostname, p));
        if (matchesDefault) {
          allowlist = userAllowlistOrOptions;
        } else {
          customBlocklist = userAllowlistOrOptions;
        }
      } else {
        // Did not match hostname, keep as customBlocklist
        customBlocklist = userAllowlistOrOptions;
      }
    }
  } else if (userAllowlistOrOptions && typeof userAllowlistOrOptions === "object") {
    allowlist = userAllowlistOrOptions.allowlist || [];
    const denylistOptions =
      userAllowlistOrOptions.denylist || userAllowlistOrOptions.blocklist || [];
    customBlocklist.push(...denylistOptions);
  }

  // 2. Allowlist override check (takes precedence over default deny patterns)
  const isExplicitlyAllowed = allowlist.some((pattern) => matchesHostPattern(hostname, pattern));
  if (isExplicitlyAllowed) {
    // If explicitly allowlisted, still check customBlocklist in case of explicit deny override
    const isExplicitlyDenied = customBlocklist.some((pattern) =>
      matchesHostPattern(hostname, pattern)
    );
    if (isExplicitlyDenied) return true;
    return false;
  }

  // 3. Custom blocklist / denylist check
  if (customBlocklist.some((pattern) => matchesHostPattern(hostname, pattern))) {
    return true;
  }

  // 4. Localhost and private IPv4/IPv6 ranges
  if (hostname === "localhost") return true;
  if (isPrivateOrLoopbackIpv4(hostname)) return true;
  if (isPrivateOrLoopbackIpv6(hostname)) return true;

  // 5. Default deny host patterns
  for (const pattern of DEFAULT_DENY_PATTERNS) {
    if (matchesHostPattern(hostname, pattern)) {
      return true;
    }
  }

  // 6. Generic Auth / SSO patterns
  if (
    hostname.startsWith("login.") ||
    hostname.startsWith("auth.") ||
    hostname === "okta.com" ||
    hostname.endsWith(".okta.com")
  ) {
    return true;
  }

  // 7. Sensitive keywords in health / medical portals
  if (
    hostname.includes("mychart") ||
    hostname.includes("patientportal") ||
    hostname.includes("healthportal")
  ) {
    return true;
  }

  // 8. Auth / Login paths
  if (AUTH_PATH_REGEX.test(parsed.pathname)) {
    return true;
  }

  return false;
}

const SENSITIVE_QUERY_PARAMS = new Set([
  "token",
  "access_token",
  "auth",
  "auth_token",
  "code",
  "password",
  "passwd",
  "key",
  "api_key",
  "secret",
  "client_secret",
  "session",
  "session_id",
  "state",
  "nonce",
  "sig",
  "signature",
  "refresh_token",
  "credential",
]);

const TRACKING_QUERY_PARAMS = new Set([
  "utm_source",
  "utm_medium",
  "utm_campaign",
  "utm_term",
  "utm_content",
  "fbclid",
  "gclid",
  "msclkid",
  "mc_cid",
  "mc_eid",
  "ref",
  "source",
  "oq",
  "ved",
  "ei",
  "sei",
  "gs_lcrp",
  "sxsrf",
  "uact",
  "form",
]);

/**
 * Sanitizes a URL by stripping credentials, sensitive auth tokens, and marketing UTM trackers,
 * while extracting the search query from supported engines (Google, Bing, DuckDuckGo, Perplexity).
 *
 * @param rawUrl The raw URL string to sanitize.
 * @returns SanitizedSearchResult with cleanUrl, domain, and optional search engine info.
 */
export function sanitizeUrlAndExtractSearchQuery(rawUrl: string): SanitizedSearchResult {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return {
      cleanUrl: rawUrl,
      sanitizedUrl: rawUrl,
      domain: "",
      searchQuery: null,
      engine: null,
      query: null,
      search: null,
    };
  }

  // Strip embedded credentials
  parsed.username = "";
  parsed.password = "";

  const domain = parsed.hostname;
  const lowerDomain = domain.toLowerCase();
  const lowerPath = parsed.pathname.toLowerCase();

  // Detect Search Engine
  let engine: "google" | "bing" | "duckduckgo" | "perplexity" | null = null;
  let rawSearchQuery: string | null = null;

  if (/(?:^|\.)google\.(?:com|[a-z]{2,3}(?:\.[a-z]{2})?)$/i.test(lowerDomain)) {
    if (lowerPath === "/search" || lowerPath === "/webhp" || lowerPath === "/url") {
      engine = "google";
      rawSearchQuery = parsed.searchParams.get("q");
    }
  } else if (/(?:^|\.)bing\.com$/i.test(lowerDomain)) {
    if (lowerPath === "/search") {
      engine = "bing";
      rawSearchQuery = parsed.searchParams.get("q");
    }
  } else if (/(?:^|\.)duckduckgo\.com$/i.test(lowerDomain)) {
    if (lowerPath === "/" || lowerPath.startsWith("/html") || lowerPath.startsWith("/lite")) {
      engine = "duckduckgo";
      rawSearchQuery = parsed.searchParams.get("q");
    }
  } else if (/(?:^|\.)perplexity\.ai$/i.test(lowerDomain)) {
    if (lowerPath === "/search" || lowerPath.startsWith("/search/")) {
      engine = "perplexity";
      rawSearchQuery = parsed.searchParams.get("q");
    }
  }

  // Strip sensitive and tracking parameters from cleanUrl
  const keysToDelete: string[] = [];
  parsed.searchParams.forEach((_val, key) => {
    const k = key.toLowerCase();
    if (SENSITIVE_QUERY_PARAMS.has(k) || TRACKING_QUERY_PARAMS.has(k)) {
      keysToDelete.push(key);
    }
  });

  for (const k of keysToDelete) {
    parsed.searchParams.delete(k);
  }

  const cleanUrl = parsed.toString();
  const trimmedQuery = rawSearchQuery ? rawSearchQuery.trim() : null;
  const searchObj =
    engine && trimmedQuery
      ? {
          engine,
          query: trimmedQuery,
        }
      : null;

  return {
    cleanUrl,
    sanitizedUrl: cleanUrl,
    domain,
    searchQuery: trimmedQuery,
    engine: searchObj ? engine : null,
    query: trimmedQuery,
    search: searchObj,
  };
}

// 1. PEM private key blocks (multi-line)
const PEM_PRIVATE_KEY_PATTERN =
  /-----BEGIN [A-Z0-9\s_-]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9\s_-]*PRIVATE KEY-----/g;

// 2. URI embedded passwords: scheme://user:pass@host -> scheme://[REDACTED]@host
const URL_PASSWORD_PATTERN = /([a-zA-Z][a-zA-Z0-9+.-]*:\/\/)(?:[^\s/@]*):(?:[^\s/]+)@/g;

// 3. .env secret key-value assignments
const ENV_SECRET_PATTERN =
  /^(\s*(?:export\s+)?(?:[A-Za-z0-9_]*?(?:API_KEY|SECRET|PASSWORD|TOKEN|DATABASE_URL)[A-Za-z0-9_]*)\s*=\s*)[^\r\n]+$/gm;

// 4. Bearer tokens: Bearer <token> (enforce >= 8 chars)
const BEARER_PATTERN = /\b(Bearer\s+)[A-Za-z0-9\-._~+/]{8,}=*/gi;

// 5. Vendor API Keys & Tokens
const API_KEY_PATTERNS = [
  // OpenAI & Anthropic keys
  /\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b/g,
  // GitHub tokens
  /\bgh[pousr]_[A-Za-z0-9]{30,}\b/g,
  // AWS Access Key ID
  /\bAKIA[0-9A-Z]{16}\b/g,
  // Google API Key
  /\bAIza[0-9A-Za-z\-_]{30,}\b/g,
  // Slack tokens
  /\bxox[baprs]-[0-9A-Za-z\-_]{10,}\b/g,
];

// 6. Email addresses (ignoring already redacted placeholders like [REDACTED]@host)
const EMAIL_PATTERN = /\b(?!REDACTED@)[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;

// 7. Phone numbers
const PHONE_PATTERN = /\b(?:\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4}\b/g;

// 8. Credit card numbers / card-like digits (13-19 digits, optionally spaced or hyphenated)
const CREDIT_CARD_PATTERN = /\b(?:\d{4}[-\s]?){3}\d{4}\b|\b\d{13,19}\b/g;

/**
 * Redacts secrets, tokens, and PII from a snippet of text and truncates to maxLength.
 *
 * @param text The input text to scrub.
 * @param maxLength Maximum length of the output string (default 4000).
 * @returns Scrubbed and bounded text snippet.
 */
export function scrubSnippet(text: string, maxLength = 4000): string {
  if (!text) {
    return "";
  }

  let scrubbed = text;

  // 1. Mask PEM private keys first
  scrubbed = scrubbed.replace(PEM_PRIVATE_KEY_PATTERN, "[REDACTED_PRIVATE_KEY]");

  // 2. Mask URL embedded passwords
  scrubbed = scrubbed.replace(URL_PASSWORD_PATTERN, "$1[REDACTED]@");

  // 3. Mask .env secret assignments
  scrubbed = scrubbed.replace(ENV_SECRET_PATTERN, "$1[REDACTED]");

  // 4. Mask Bearer authorization tokens
  scrubbed = scrubbed.replace(BEARER_PATTERN, "$1[REDACTED]");

  // 5. Mask vendor API keys
  for (const pattern of API_KEY_PATTERNS) {
    scrubbed = scrubbed.replace(pattern, "[REDACTED]");
  }

  // 6. Mask emails
  scrubbed = scrubbed.replace(EMAIL_PATTERN, "[REDACTED_EMAIL]");

  // 7. Mask phone numbers
  scrubbed = scrubbed.replace(PHONE_PATTERN, "[REDACTED_PHONE]");

  // 8. Mask credit card numbers
  scrubbed = scrubbed.replace(CREDIT_CARD_PATTERN, "[REDACTED_CARD]");

  // 9. Enforce max length cap cleanly
  if (scrubbed.length > maxLength) {
    scrubbed = scrubbed.slice(0, maxLength);
  }

  return scrubbed;
}
