/** Dates are shown on the Philippine calendar, matching billing on the API, regardless of device timezone. */
export const APP_TIME_ZONE = "Asia/Manila";

/** Long calendar date for user-facing copy, e.g. "January 10, 2027". Empty when missing/invalid. */
export function formatLongDate(value) {
  if (value == null || value === "") return "";
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-US", {
    month: "long",
    day: "numeric",
    year: "numeric",
    timeZone: APP_TIME_ZONE,
  });
}
