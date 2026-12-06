import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchEmails } from "../api";
import { buildGmailThreadUrl, formatUtcTimestamp } from "../utils";

describe("email utils and API contract validation", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("builds encoded Gmail thread URLs and formats UTC timestamps consistently", () => {
    expect(buildGmailThreadUrl("th/123?x")).toBe(
      "https://mail.google.com/mail/u/0/#inbox/th%2F123%3Fx",
    );
    expect(formatUtcTimestamp("2026-12-06T12:34:56Z")).toBe("2026-12-06 12:34 UTC");
    expect(
      formatUtcTimestamp("2026-12-06T12:34:56Z", { includeSeconds: true }),
    ).toBe("2026-12-06 12:34:56 UTC");
    expect(formatUtcTimestamp(null, { fallback: "shortly" })).toBe("shortly");
    expect(formatUtcTimestamp("not-a-date")).toBe("not-a-date");
  });

  it("rejects invalid tray or topic enum values returned by the API", async () => {
    const baseItem = {
      id: "11111111-1111-1111-1111-111111111111",
      gmail_message_id: "gm-1",
      thread_id: "th-1",
      from_name: "Sender",
      from_email: "sender@example.com",
      from_domain: "example.com",
      subject: "Subject",
      snippet: "Snippet",
      received_at: "2026-12-06T12:00:00Z",
      has_unsubscribe: false,
      is_reply_to_me: false,
      gmail_is_unread: true,
      is_read: false,
      tray: "invented_tray",
      topic: "career",
      urgency: 3,
      is_handled: false,
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({ emails: [baseItem], total: 1, limit: 50, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(fetchEmails({})).rejects.toThrow(/Invalid tray contract/i);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            emails: [{ ...baseItem, tray: "updates", topic: "unknown_topic" }],
            total: 1,
            limit: 50,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(fetchEmails({})).rejects.toThrow(/Invalid topic contract/i);
  });
});
