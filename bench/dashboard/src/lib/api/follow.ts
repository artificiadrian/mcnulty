/**
 * Asks for the newest version of something that keeps changing. Only one question is open at a time, and the next
 * one waits as long as the last answer took. So a slow answer still arrives, and it cannot keep the server busy.
 */
export function follow(ask: (version: string) => Promise<void>) {
  let wanted: string | undefined;
  let asked: string | undefined;
  let busy = false;
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;

  function look() {
    if (busy || stopped || wanted === undefined || wanted === asked) return;
    busy = true;
    asked = wanted;
    const began = performance.now();
    void ask(asked).finally(() => {
      if (stopped) return;
      timer = setTimeout(() => {
        busy = false;
        look();
      }, performance.now() - began);
    });
  }

  return {
    want(version: string) {
      wanted = version;
      look();
    },
    stop() {
      stopped = true;
      clearTimeout(timer);
    },
  };
}
