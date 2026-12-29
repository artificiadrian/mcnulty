import type { Incident, Run } from "#lib/api/schema.ts";

export interface Outage {
  start: number;
  end: number;
  service: string;
  texts: string[];
}

/** From a service's first bad change to its next good one, or to `end`. */
export function findOutages(incidents: Incident[], end: number) {
  const open = new Map<string, Outage>();
  const outages: Outage[] = [];
  for (const { time, service, text, bad } of incidents) {
    const outage = open.get(service);
    if (bad && outage) outage.texts.push(text);
    else if (bad) {
      const started = { service, texts: [text], start: time, end: Math.max(end, time) };
      open.set(service, started);
      outages.push(started);
    } else if (outage) {
      outage.end = time;
      open.delete(service);
    }
  }
  return outages;
}

export function outages(run: Pick<Run, "incidents">) {
  return findOutages(run.incidents, run.incidents.at(-1)?.time ?? 0).length;
}
