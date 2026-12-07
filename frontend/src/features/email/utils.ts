export function buildGmailThreadUrl(threadId: string): string {
  return `https://mail.google.com/mail/u/0/#inbox/${encodeURIComponent(threadId)}`;
}

export function formatUtcTimestamp(
  isoString: string | null,
  options?: { includeSeconds?: boolean; fallback?: string },
): string {
  if (!isoString) {
    return options?.fallback ?? "";
  }
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  const sliceLength = options?.includeSeconds ? 19 : 16;
  return `${parsed.toISOString().replace("T", " ").slice(0, sliceLength)} UTC`;
}
