/** Server timestamps are UTC; some arrive without a zone ("2026-12-11T10:05:31.244"), which browsers would read as
 * local time (5 h 30 min off in India). Treat a zone-less timestamp as UTC. Returns milliseconds, NaN if unparsable. */
export function serverTime(value: string | null | undefined): number {
  if (!value) return Number.NaN;
  const zoned = /(?:Z|[+-]\d\d:?\d\d)$/i.test(value.trim()) ? value.trim() : `${value.trim()}Z`;
  return Date.parse(zoned);
}
