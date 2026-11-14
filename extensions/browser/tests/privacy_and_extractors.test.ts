import { describe, it, expect } from "vitest";
import {
  DEFAULT_DENY_PATTERNS,
  isUrlBlocked,
  sanitizeUrlAndExtractSearchQuery,
  scrubSnippet,
} from "../src/privacy";
import {
  extractReadableSnippet,
  extractAiChatTurn,
} from "../src/extractors";

describe("Review Focus #1: Privacy Filter & isUrlBlocked", () => {
  it("exports a non-empty list of DEFAULT_DENY_PATTERNS", () => {
    expect(Array.isArray(DEFAULT_DENY_PATTERNS)).toBe(true);
    expect(DEFAULT_DENY_PATTERNS.length).toBeGreaterThan(0);
    expect(DEFAULT_DENY_PATTERNS).toContain("mail.google.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("docs.google.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("slack.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("notion.so");
    expect(DEFAULT_DENY_PATTERNS).toContain("mail.yahoo.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("1password.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("turbotax.intuit.com");
    expect(DEFAULT_DENY_PATTERNS).toContain("*.local");
  });

  describe("Non-HTTP protocols and browser internal pages", () => {
    it.each([
      "chrome://settings",
      "chrome://extensions",
      "chrome-extension://abcdefghijklmnopqrstuvwxyz/options.html",
      "about:blank",
      "about:config",
      "file:///etc/passwd",
      "file:///Users/pawankumar/secret.txt",
      "data:text/html,<html><body>malicious</body></html>",
      "javascript:alert(document.cookie)",
      "view-source:https://example.com",
    ])("blocks protocol/internal URL: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it("blocks malformed URLs safely", () => {
      expect(isUrlBlocked("not-a-url")).toBe(true);
      expect(isUrlBlocked("://missing-scheme")).toBe(true);
      expect(isUrlBlocked("")).toBe(true);
    });
  });

  describe("Localhost, Loopback, CG-NAT, and RFC1918 Private IP ranges", () => {
    it.each([
      "http://localhost",
      "http://localhost:3000",
      "http://localhost:8080/dashboard",
      "https://localhost/api",
      "http://127.0.0.1",
      "http://127.0.0.1:8420/v1/events",
      "http://127.0.1.1:5000",
      "http://0.0.0.0",
      "http://0.0.0.0:8000",
      "http://10.0.0.1",
      "http://10.200.1.50:8080/internal",
      "http://172.16.0.1",
      "http://172.24.50.1:3000",
      "http://172.31.255.255",
      "http://192.168.0.1",
      "http://192.168.1.100:9090",
      "http://169.254.169.254/latest/meta-data/",
    ])("blocks private/local IPv4 address: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it.each([
      "http://100.64.0.1",
      "http://100.100.50.1:8080",
      "http://100.127.255.255",
    ])("blocks CG-NAT RFC6598 addresses (100.64.0.0/10): %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it.each([
      "http://100.63.255.255",
      "http://100.128.0.1",
    ])("allows non-CG-NAT 100.* public IPs: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(false);
    });

    it.each([
      "http://[::1]",
      "http://[::1]:8080/test",
      "http://[fe80::1]/path",
      "http://[fc00::1]/path",
      "http://[fd12:3456:789a::1]",
    ])("blocks IPv6 loopback and unique local addresses: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it.each([
      "http://[::]:8420",
      "http://[0:0:0:0:0:0:0:0]:8420",
      "http://[::ffff:127.0.0.1]:8420",
      "http://[::ffff:192.168.1.1]",
      "http://[::ffff:10.0.0.1]",
    ])("blocks IPv6 unspecified (::) and IPv4-mapped loopback/private addresses: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it("allows non-private public IP addresses", () => {
      expect(isUrlBlocked("http://8.8.8.8")).toBe(false);
      expect(isUrlBlocked("http://172.32.0.1")).toBe(false);
      expect(isUrlBlocked("http://93.184.216.34")).toBe(false);
    });
  });

  describe("Single-label hostnames and Intranet / Local TLDs", () => {
    it.each([
      "http://router",
      "http://router:8080/admin",
      "http://nas",
      "http://printer/status",
    ])("blocks single-label hostnames without dots: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it.each([
      "http://device.local",
      "http://dashboard.internal",
      "http://wiki.corp",
      "http://gateway.lan",
      "http://nas.home.arpa",
    ])("blocks intranet local TLDs: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });
  });

  describe("Default blocked SaaS, webmail, and collaboration domains", () => {
    it.each([
      "https://mail.google.com/mail/u/0/#inbox",
      "https://docs.google.com/document/d/12345/edit",
      "https://sheets.google.com/spreadsheets/d/12345/edit",
      "https://slides.google.com/presentation/d/12345/edit",
      "https://drive.google.com/drive/my-drive",
      "https://calendar.google.com/calendar/u/0/r",
      "https://slack.com",
      "https://app.slack.com/client/T00000000/C00000000",
      "https://workspace.slack.com",
      "https://discord.com/channels/@me",
      "https://discord.com/app",
      "https://outlook.live.com/mail/0/",
      "https://outlook.office.com/mail/",
      "https://outlook.office365.com/owa/",
      "https://mail.yahoo.com",
      "https://mail.proton.me/u/0/inbox",
      "https://proton.me",
      "https://protonmail.com",
      "https://mail.aol.com",
      "https://fastmail.com",
      "https://notion.so/my-workspace/page-123",
      "https://www.notion.so/notes",
    ])("blocks sensitive SaaS / webmail domain by default: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });
  });

  describe("Web password vaults and Tax portals", () => {
    it.each([
      "https://1password.com",
      "https://vault.bitwarden.com/#/vault",
      "https://bitwarden.com",
      "https://lastpass.com",
      "https://dashlane.com",
      "https://keepersecurity.com",
    ])("blocks password vault portals: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });

    it.each([
      "https://turbotax.intuit.com",
      "https://taxact.com",
      "https://hrblock.com",
      "https://irs.gov/payments",
    ])("blocks tax portals: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });
  });

  describe("Auth, SSO portals, and login paths", () => {
    it.each([
      "https://accounts.google.com/signin/v2/identifier",
      "https://login.microsoftonline.com/common/oauth2/authorize",
      "https://login.live.com/login.srf",
      "https://login.yahoo.com",
      "https://signin.aws.amazon.com",
      "https://sso.acme.com",
      "https://idp.myorg.net",
      "https://identity.company.org",
      "https://company.okta.com",
      "https://auth0.com/login",
      "https://auth.github.com",
      "https://gitlab.com/users/sign_in",
      "https://example.com/login",
      "https://example.com/signin",
      "https://example.com/oauth/authorize",
      "https://example.com/auth/sso",
      "https://example.com/2fa/verify",
      "https://example.com/mfa/challenge",
    ])("blocks auth/SSO/login endpoints: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });
  });

  describe("Banking, financial, and medical domains", () => {
    it.each([
      "https://chase.com",
      "https://www.chase.com/personal/banking",
      "https://bankofamerica.com",
      "https://wellsfargo.com",
      "https://citi.com",
      "https://fidelity.com",
      "https://vanguard.com",
      "https://schwab.com",
      "https://paypal.com/myaccount/summary",
      "https://dashboard.stripe.com",
      "https://venmo.com",
      "https://capitalone.com",
      "https://mychart.org",
      "https://patient.healthportal.com",
      "https://kp.org/health",
    ])("blocks banking or medical portals: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(true);
    });
  });

  describe("Case insensitivity, subdomains, and punycode edge cases", () => {
    it("handles uppercase and mixed case hostnames", () => {
      expect(isUrlBlocked("https://MAIL.GOOGLE.COM/inbox")).toBe(true);
      expect(isUrlBlocked("https://Docs.Google.Com/document")).toBe(true);
      expect(isUrlBlocked("http://LOCALHOST:8080")).toBe(true);
      expect(isUrlBlocked("https://APP.SLACK.COM/client")).toBe(true);
    });

    it("handles punycode domains", () => {
      expect(isUrlBlocked("https://xn--e1afmkfd.xn--p1ai")).toBe(false);
      expect(
        isUrlBlocked("https://xn--chse-qqa.com", undefined, ["xn--chse-qqa.com"])
      ).toBe(true);
    });
  });

  describe("Critical #1: Strict Positional & Typed Semantics", () => {
    it("treats second argument array as an allowlist strictly", () => {
      // 2nd arg array is allowlist: github.com is allowed
      expect(isUrlBlocked("https://github.com", ["github.com"])).toBe(false);
      // slack.com is blocked by default; passing github.com allowlist does not unblock slack
      expect(isUrlBlocked("https://slack.com", ["github.com"])).toBe(true);
    });

    it("allows notion.so when explicitly in userAllowlist array", () => {
      const notionUrl = "https://www.notion.so/my-org/my-page-123";
      expect(isUrlBlocked(notionUrl)).toBe(true);
      expect(isUrlBlocked(notionUrl, ["notion.so"])).toBe(false);
      expect(isUrlBlocked("https://notion.so/notes", ["notion.so"])).toBe(false);
      expect(isUrlBlocked("https://notion.so/notes", { allowlist: ["notion.so"] })).toBe(false);
    });

    it("does not unblock other default-blocked domains when notion.so is allowlisted", () => {
      expect(isUrlBlocked("https://mail.google.com/inbox", ["notion.so"])).toBe(true);
      expect(isUrlBlocked("https://slack.com", ["notion.so"])).toBe(true);
      expect(isUrlBlocked("https://accounts.google.com", ["notion.so"])).toBe(true);
    });

    it("blocks custom domains passed in userDenylist (3rd arg) or options object", () => {
      const target = "https://custom-competitor.com/pricing";
      expect(isUrlBlocked(target)).toBe(false);

      // Using 3rd arg (userDenylist)
      expect(isUrlBlocked(target, undefined, ["custom-competitor.com"])).toBe(true);
      // Using options object
      expect(isUrlBlocked(target, { denylist: ["custom-competitor.com"] })).toBe(true);
      expect(isUrlBlocked(target, { blocklist: ["custom-competitor.com"] })).toBe(true);
    });

    it("supports wildcard subdomains in custom denylist", () => {
      expect(
        isUrlBlocked("https://api.custom-corp.org/docs", undefined, ["*.custom-corp.org"])
      ).toBe(true);
      expect(
        isUrlBlocked("https://custom-corp.org", undefined, ["*.custom-corp.org"])
      ).toBe(true);
      expect(
        isUrlBlocked("https://unrelated.org", undefined, ["*.custom-corp.org"])
      ).toBe(false);
    });
  });

  describe("Allowed public websites", () => {
    it.each([
      "https://github.com/facebook/react",
      "https://en.wikipedia.org/wiki/TypeScript",
      "https://developer.mozilla.org/en-US/docs/Web/JavaScript",
      "https://news.ycombinator.com",
      "https://stackoverflow.com/questions/12345/help",
    ])("allows public reference page: %s", (url) => {
      expect(isUrlBlocked(url)).toBe(false);
    });
  });
});

describe("Review Focus #1 & Critical #3: sanitizeUrlAndExtractSearchQuery", () => {
  it("strips embedded username and password credentials from URLs", () => {
    const raw = "https://admin:SuperSecretPassword123@example.com/api/v1/resource";
    const res = sanitizeUrlAndExtractSearchQuery(raw);
    expect(res.cleanUrl).toBe("https://example.com/api/v1/resource");
    expect(res.cleanUrl).not.toContain("admin");
    expect(res.cleanUrl).not.toContain("SuperSecretPassword123");
    expect(res.domain).toBe("example.com");
  });

  it("strips auth, session, token, and password query parameters", () => {
    const raw =
      "https://example.com/dashboard?token=eyJhbGciOi...&access_token=xyz&code=abc12345&password=p&key=secretKey&session_id=sess99&keep=true";
    const res = sanitizeUrlAndExtractSearchQuery(raw);
    expect(res.cleanUrl).toContain("keep=true");
    expect(res.cleanUrl).not.toContain("token=");
    expect(res.cleanUrl).not.toContain("access_token=");
    expect(res.cleanUrl).not.toContain("code=");
    expect(res.cleanUrl).not.toContain("password=");
    expect(res.cleanUrl).not.toContain("key=");
    expect(res.cleanUrl).not.toContain("session_id=");
  });

  it("strips UTM and tracking parameters", () => {
    const raw =
      "https://example.com/article?id=42&utm_source=twitter&utm_medium=social&utm_campaign=launch&fbclid=IwAR0&gclid=CjwKCA&msclkid=123";
    const res = sanitizeUrlAndExtractSearchQuery(raw);
    expect(res.cleanUrl).toBe("https://example.com/article?id=42");
    expect(res.domain).toBe("example.com");
    expect(res.searchQuery).toBeNull();
  });

  describe("Search Engine Query Extraction and Secret Scrubbing", () => {
    it("extracts Google search query and strips extra tracking params", () => {
      const raw =
        "https://www.google.com/search?q=how+to+build+mv3+chrome+extension&oq=how+to+build&token=secret&utm_source=test";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("www.google.com");
      expect(res.searchQuery).toBe("how to build mv3 chrome extension");
      expect(res.engine).toBe("google");
      expect(res.search).toEqual({
        engine: "google",
        query: "how to build mv3 chrome extension",
      });
      expect(res.cleanUrl).toContain("q=how+to+build+mv3+chrome+extension");
      expect(res.cleanUrl).not.toContain("token=secret");
      expect(res.cleanUrl).not.toContain("utm_source=");
    });

    it("handles Google root search path with q parameter", () => {
      const raw = "https://www.google.com/?q=hello+world";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("www.google.com");
      expect(res.searchQuery).toBe("hello world");
      expect(res.engine).toBe("google");
      expect(res.cleanUrl).toContain("q=hello+world");
    });

    it("extracts Bing search query", () => {
      const raw =
        "https://www.bing.com/search?q=personal+intelligence+memory+agent&form=QBLH&token=badtoken";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("www.bing.com");
      expect(res.searchQuery).toBe("personal intelligence memory agent");
      expect(res.engine).toBe("bing");
      expect(res.search).toEqual({
        engine: "bing",
        query: "personal intelligence memory agent",
      });
      expect(res.cleanUrl).not.toContain("token=");
    });

    it("extracts DuckDuckGo search query", () => {
      const raw =
        "https://duckduckgo.com/?q=typescript+generic+constraints+best+practices&ia=web&token=leak";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("duckduckgo.com");
      expect(res.searchQuery).toBe("typescript generic constraints best practices");
      expect(res.engine).toBe("duckduckgo");
      expect(res.cleanUrl).not.toContain("token=");
    });

    it("extracts Perplexity search query", () => {
      const raw =
        "https://www.perplexity.ai/search?q=local+deep+research+ollama+models&auth_token=supersecret";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("www.perplexity.ai");
      expect(res.searchQuery).toBe("local deep research ollama models");
      expect(res.engine).toBe("perplexity");
      expect(res.cleanUrl).not.toContain("auth_token=");
    });

    it("scrubs API keys and secrets inside search query and cleanUrl", () => {
      const raw =
        "https://www.google.com/search?q=how+to+debug+sk-proj-1234567890abcdefghijklmnopqrstuvw+error";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.searchQuery).not.toContain("sk-proj-");
      expect(res.searchQuery).toContain("[REDACTED]");
      expect(res.cleanUrl).not.toContain("sk-proj-");
      expect(decodeURIComponent(res.cleanUrl)).toContain("[REDACTED]");
    });

    it("scrubs Bearer tokens and email addresses in Perplexity search URLs", () => {
      const raw =
        "https://www.perplexity.ai/search?q=check+Bearer+eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig+for+user@company.com";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.searchQuery).not.toContain("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9");
      expect(res.searchQuery).not.toContain("user@company.com");
      expect(res.searchQuery).toContain("Bearer [REDACTED]");
      expect(res.searchQuery).toContain("[REDACTED_EMAIL]");
      expect(res.cleanUrl).not.toContain("user@company.com");
    });

    it("returns null searchQuery for non-search engines or pages without query", () => {
      const raw = "https://github.com/search?q=something";
      const res = sanitizeUrlAndExtractSearchQuery(raw);
      expect(res.domain).toBe("github.com");
      expect(res.searchQuery).toBeNull();
      expect(res.engine).toBeNull();
      expect(res.search).toBeNull();
    });
  });
});

describe("Review Focus #3: Secret & PII Scrubber (scrubSnippet)", () => {
  it("redacts PEM private key blocks", () => {
    const text =
      "Config loaded:\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0r1234567890abcdef\n-----END RSA PRIVATE KEY-----\nEnd of cert";
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).not.toContain("MIIEowIBAAKCAQEA0r1234567890abcdef");
    expect(scrubbed).toContain("[REDACTED_PRIVATE_KEY]");
  });

  it("redacts URL embedded passwords", () => {
    const text = "Connect to postgresql://postgres:SuperSecretP@ss@database.internal:5432/db";
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).not.toContain("SuperSecretP@ss");
    expect(scrubbed).toContain("postgresql://[REDACTED]@database.internal:5432/db");
  });

  it("redacts .env lines with secrets", () => {
    const text = [
      "export OPENAI_API_KEY=sk-proj-1234567890123456789012345",
      "DATABASE_URL=postgres://localhost/mydb",
      "MY_API_SECRET=my_secret_token_12345",
      "APP_PORT=3000",
    ].join("\n");
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).toContain("export OPENAI_API_KEY=[REDACTED]");
    expect(scrubbed).toContain("DATABASE_URL=[REDACTED]");
    expect(scrubbed).toContain("MY_API_SECRET=[REDACTED]");
    expect(scrubbed).toContain("APP_PORT=3000");
  });

  it("redacts Bearer tokens but ignores normal words like 'Bearer of bad news'", () => {
    const text =
      "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig is valid. Bearer of bad news should not be scrubbed.";
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).toContain("Bearer [REDACTED]");
    expect(scrubbed).not.toContain("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9");
    expect(scrubbed).toContain("Bearer of bad news");
  });

  it("redacts vendor API keys (OpenAI, Anthropic, GitHub, AWS, Google, Slack)", () => {
    const text = [
      "OpenAI: sk-proj-1234567890abcdefghijklmnopqrstuvw",
      "Anthropic: sk-ant-api03-1234567890abcdefghijklmnopqrstuvw",
      "GitHub: ghp_1234567890abcdefghijklmnopqrstuvwxyz1234",
      "AWS: AKIAIOSFODNN7EXAMPLE",
      "Google: AIzaSyD-1234567890abcdefghijklmnopqrstuvw",
      "Slack: xoxb-1234567890-1234567890123-abcdefghijkl",
    ].join("\n");
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).not.toContain("sk-proj-");
    expect(scrubbed).not.toContain("sk-ant-");
    expect(scrubbed).not.toContain("ghp_");
    expect(scrubbed).not.toContain("AKIAIOSFODNN7EXAMPLE");
    expect(scrubbed).not.toContain("AIzaSyD-");
    expect(scrubbed).not.toContain("xoxb-");
    expect(scrubbed).toContain("[REDACTED]");
  });

  it("redacts email addresses", () => {
    const text = "Contact Alice at alice.smith@engineering.example.co.uk or bob@gmail.com";
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).not.toContain("alice.smith@engineering.example.co.uk");
    expect(scrubbed).not.toContain("bob@gmail.com");
    expect(scrubbed).toContain("[REDACTED_EMAIL]");
  });

  it("redacts phone numbers", () => {
    const text = "Call +1 (555) 123-4567 or 415-555-0199 for support";
    const scrubbed = scrubSnippet(text);
    expect(scrubbed).not.toContain("555-123-4567");
    expect(scrubbed).not.toContain("415-555-0199");
    expect(scrubbed).toContain("[REDACTED_PHONE]");
  });

  describe("Minor Polish: Credit card vs Timestamp distinction", () => {
    it("redacts separator-grouped cards and Luhn-valid cards", () => {
      const text =
        "Payment with card 4532-1234-5678-9012 and contiguous valid card 4111111111111111";
      const scrubbed = scrubSnippet(text);
      expect(scrubbed).not.toContain("4532-1234-5678-9012");
      expect(scrubbed).not.toContain("4111111111111111");
      expect(scrubbed).toContain("[REDACTED_CARD]");
    });

    it("does NOT mangle epoch millisecond timestamps into [REDACTED_CARD]", () => {
      const text = "Event recorded at timestamp 1731500000000 in cluster logs";
      const scrubbed = scrubSnippet(text);
      expect(scrubbed).toContain("1731500000000");
      expect(scrubbed).not.toContain("[REDACTED_CARD]");
    });
  });

  it("bounds output length strictly at maxChars (default 4000)", () => {
    const longText = "A".repeat(10000);
    const scrubbedDefault = scrubSnippet(longText);
    expect(scrubbedDefault.length).toBe(4000);

    const scrubbedCustom = scrubSnippet(longText, 500);
    expect(scrubbedCustom.length).toBe(500);
  });
});

describe("Review Focus #3 & Important #5: DOM Readable Snippet Extractor (extractReadableSnippet)", () => {
  it("strips script, style, nav, aside, footer, header, form, textarea, select, button, dialog, and sensitive inputs", () => {
    const html = `
      <!DOCTYPE html>
      <html>
        <head>
          <style>body { color: red; }</style>
          <script>console.log("secret inline code");</script>
        </head>
        <body>
          <header>
            <p>Header user@domain.com banner</p>
          </header>
          <nav>
            <a href="/">Home</a>
            <a href="/login">Login</a>
          </nav>
          <aside>
            <p>Sponsored ad sidebar content</p>
          </aside>
          <dialog open>
            <p>Modal alert dialog message</p>
          </dialog>
          <main>
            <article>
              <h1>Deep Dive into TypeScript 5.7</h1>
              <p>TypeScript 5.7 brings incredible performance improvements and type safety.</p>
              <div aria-hidden="true">Hidden decorative icon label</div>
              <form>
                <textarea>secret user feedback in textarea</textarea>
                <select><option>Option 1</option></select>
                <button type="submit">Submit Payment</button>
                <label>Card: <input autocomplete="cc-number" value="4532-1234-5678-9012" /></label>
                <input type="password" value="SuperSecretPassword" />
                <input type="hidden" name="csrf" value="token_val" />
              </form>
            </article>
          </main>
          <footer>
            <p>Copyright 2026 Acme Corp</p>
          </footer>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const snippet = extractReadableSnippet(doc);

    expect(snippet).toContain("Deep Dive into TypeScript 5.7");
    expect(snippet).toContain("TypeScript 5.7 brings incredible performance improvements");
    expect(snippet).not.toContain("color: red");
    expect(snippet).not.toContain("secret inline code");
    expect(snippet).not.toContain("Header user@domain.com");
    expect(snippet).not.toContain("Sponsored ad sidebar");
    expect(snippet).not.toContain("Modal alert dialog");
    expect(snippet).not.toContain("secret user feedback in textarea");
    expect(snippet).not.toContain("Submit Payment");
    expect(snippet).not.toContain("Hidden decorative icon");
    expect(snippet).not.toContain("SuperSecretPassword");
    expect(snippet).not.toContain("4532-1234-5678-9012");

    // Verify original document was not mutated
    expect(doc.querySelector("header")).not.toBeNull();
    expect(doc.querySelector("textarea")).not.toBeNull();
    expect(doc.querySelector("form")).not.toBeNull();
  });

  it("enforces max length cap cleanly", () => {
    const html = `
      <html>
        <body>
          <article>
            <p>${"Paragraph text content that repeats. ".repeat(300)}</p>
          </article>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const snippet = extractReadableSnippet(doc, 200);
    expect(snippet.length).toBeLessThanOrEqual(200);
  });

  it("scrubs secrets in readable content", () => {
    const html = `
      <html>
        <body>
          <article>
            <h1>API Guide</h1>
            <p>Use your key: sk-proj-1234567890abcdefghijklmnopqrstuvw to authenticate.</p>
          </article>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const snippet = extractReadableSnippet(doc);
    expect(snippet).not.toContain("sk-proj-");
    expect(snippet).toContain("[REDACTED]");
  });
});

describe("Review Focus #3 & Important #6: AI Chat Turn Extractor (extractAiChatTurn)", () => {
  it("returns null for unsupported domains", () => {
    const doc = new DOMParser().parseFromString("<html><body>Hello</body></html>", "text/html");
    expect(extractAiChatTurn("https://wikipedia.org", doc)).toBeNull();
    expect(extractAiChatTurn("wikipedia.org", doc)).toBeNull();
    expect(extractAiChatTurn("https://github.com", doc)).toBeNull();
  });

  it("returns null when no chat turns exist in supported host DOM", () => {
    const doc = new DOMParser().parseFromString("<html><body>Empty page</body></html>", "text/html");
    expect(extractAiChatTurn("https://chatgpt.com", doc)).toBeNull();
    expect(extractAiChatTurn("https://claude.ai", doc)).toBeNull();
    expect(extractAiChatTurn("https://gemini.google.com", doc)).toBeNull();
  });

  it("extracts user and assistant turns for chatgpt.com via data-message-author-role", () => {
    const html = `
      <html>
        <body>
          <div data-testid="conversation-turn-1">
            <div data-message-author-role="user">
              How do I write an MV3 background worker?
            </div>
          </div>
          <div data-testid="conversation-turn-2">
            <div data-message-author-role="assistant">
              Use chrome.storage.local for batching events and chrome.alarms for scheduling.
            </div>
          </div>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const turns = extractAiChatTurn("https://chatgpt.com/c/123-abc", doc);

    expect(turns).not.toBeNull();
    expect(turns!.length).toBe(2);
    expect(turns![0].role).toBe("user");
    expect(turns![0].text).toContain("How do I write an MV3 background worker?");
    expect(turns![1].role).toBe("assistant");
    expect(turns![1].text).toContain("Use chrome.storage.local for batching events");
  });

  it("extracts turns via ChatGPT fallback container when data-message-author-role is missing", () => {
    const html = `
      <html>
        <body>
          <div data-testid="conversation-turn-1">
            <p>User question without role attribute</p>
          </div>
          <div data-testid="conversation-turn-2">
            <p>Assistant response without role attribute</p>
          </div>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const turns = extractAiChatTurn("chatgpt.com", doc);

    expect(turns).not.toBeNull();
    expect(turns!.length).toBe(2);
    expect(turns![0].role).toBe("user");
    expect(turns![0].text).toBe("User question without role attribute");
    expect(turns![1].role).toBe("assistant");
    expect(turns![1].text).toBe("Assistant response without role attribute");
  });

  it("extracts user and assistant turns for claude.ai and deduplicates nested wrappers", () => {
    const html = `
      <html>
        <body>
          <div class="font-user-message" data-testid="user-message">
            <span class="font-user-message">Can you explain personalized PageRank?</span>
          </div>
          <div class="font-claude-message">
            <div class="claude-message">
              Personalized PageRank computes random walks starting from user seed nodes.
            </div>
          </div>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const turns = extractAiChatTurn("claude.ai", doc);

    expect(turns).not.toBeNull();
    // Must NOT have 4 turns from nested matches, only 2 top-level turns
    expect(turns!.length).toBe(2);
    expect(turns![0].role).toBe("user");
    expect(turns![0].text).toContain("Can you explain personalized PageRank?");
    expect(turns![1].role).toBe("assistant");
    expect(turns![1].text).toContain("Personalized PageRank computes random walks");
  });

  it("extracts multi-paragraph Gemini responses and strips action bars", () => {
    const html = `
      <html>
        <body>
          <user-query>
            <div class="query-content">Show me SQLite FTS5 syntax</div>
          </user-query>
          <model-response>
            <div class="response-content">
              <p>CREATE VIRTUAL TABLE documents USING fts5(content);</p>
              <p>You can also create prefix indexes: tokenize='porter unicode61'.</p>
            </div>
            <div class="action-bar">
              <button>Copy code</button>
              <button>Share response</button>
            </div>
          </model-response>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const turns = extractAiChatTurn("https://gemini.google.com/app", doc);

    expect(turns).not.toBeNull();
    expect(turns!.length).toBe(2);
    expect(turns![0].role).toBe("user");
    expect(turns![0].text).toContain("Show me SQLite FTS5 syntax");
    expect(turns![1].role).toBe("assistant");
    expect(turns![1].text).toContain("CREATE VIRTUAL TABLE documents USING fts5(content);");
    expect(turns![1].text).toContain("You can also create prefix indexes: tokenize='porter unicode61'.");
    expect(turns![1].text).not.toContain("Copy code");
    expect(turns![1].text).not.toContain("Share response");
  });

  it("scrubs secrets inside extracted AI turns", () => {
    const html = `
      <html>
        <body>
          <div data-message-author-role="user">
            My key is sk-proj-1234567890abcdefghijklmnopqrstuvw and email is test@company.com
          </div>
          <div data-message-author-role="assistant">
            Got it, your token Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig is noted.
          </div>
        </body>
      </html>
    `;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const turns = extractAiChatTurn("chatgpt.com", doc);

    expect(turns).not.toBeNull();
    expect(turns![0].text).not.toContain("sk-proj-");
    expect(turns![0].text).not.toContain("test@company.com");
    expect(turns![0].text).toContain("[REDACTED]");
    expect(turns![0].text).toContain("[REDACTED_EMAIL]");
    expect(turns![1].text).not.toContain("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9");
    expect(turns![1].text).toContain("Bearer [REDACTED]");
  });
});
