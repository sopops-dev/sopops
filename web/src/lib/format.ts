// Every date and number the UI shows, written one way: "Jan 4, 2027", "1:41 PM", "1,250".
const LOCALE = "en-US";
type When = string | number | Date;

/** "Jan 4, 2027". `utc` for a day the server counted in UTC. */
export const fmtDate = (t: When, utc = false) => new Date(t).toLocaleDateString(LOCALE, { month: "short", day: "numeric", year: "numeric", timeZone: utc ? "UTC" : undefined });
/** "Jan 4", where the year is already clear (chart axes, ranges). */
export const fmtDay = (t: When, utc = false) => new Date(t).toLocaleDateString(LOCALE, { month: "short", day: "numeric", timeZone: utc ? "UTC" : undefined });
/** "January 2027" */
export const fmtMonth = (t: When) => new Date(t).toLocaleDateString(LOCALE, { month: "long", year: "numeric", timeZone: "UTC" });
/** "1:41 PM" */
export const fmtTime = (t: When) => new Date(t).toLocaleTimeString(LOCALE, { hour: "numeric", minute: "2-digit" });
/** "Jan 4, 2027, 1:41 PM" */
export const fmtDateTime = (t: When) => `${fmtDate(t)}, ${fmtTime(t)}`;
/** "1,250" */
export const fmtNum = (n: number, digits = 0) => n.toLocaleString(LOCALE, { maximumFractionDigits: digits });
