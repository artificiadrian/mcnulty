/** Far more than a folded text shows, so its rest is only parsed and drawn once it is opened. */
const most = 6000;

/** The start of a text for its folded view, up to the end of a line where there is one. */
export function opening(text: string) {
  if (text.length <= most) return text;
  const start = text.slice(0, most);
  const end = start.lastIndexOf("\n");
  return end > most / 2 ? start.slice(0, end) : start;
}
