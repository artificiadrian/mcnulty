/** The part of a document that says whether its tab is in view. */
export type Tab = Pick<Document, "hidden" | "addEventListener" | "removeEventListener">;

/**
 * Ask again and again, `pause` milliseconds after each answer. A hidden tab asks nothing, and asks at once when it
 * comes back into view. Returns what ends it.
 */
export function repeat(ask: () => Promise<unknown>, pause: () => number, tab: Tab = document) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let asking = false;
  let stopped = false;

  function plan() {
    clearTimeout(timer);
    if (!stopped && !tab.hidden) timer = setTimeout(start, pause());
  }

  function start() {
    asking = true;
    void ask().finally(() => {
      asking = false;
      plan();
    });
  }

  function look() {
    clearTimeout(timer);
    if (!tab.hidden && !asking) start();
  }

  tab.addEventListener("visibilitychange", look);
  plan();
  return () => {
    stopped = true;
    clearTimeout(timer);
    tab.removeEventListener("visibilitychange", look);
  };
}
