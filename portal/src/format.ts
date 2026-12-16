/** "12 Dec 2026, 14:05" in the reader's own locale. */
export const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
