/** The current time. It moves once a second while `running`. */
export class Clock {
  now = $state(Date.now());

  constructor(running: () => boolean) {
    $effect(() => {
      if (!running()) return;
      this.now = Date.now();
      const timer = setInterval(() => {
        this.now = Date.now();
      }, 1000);
      return () => clearInterval(timer);
    });
  }
}
