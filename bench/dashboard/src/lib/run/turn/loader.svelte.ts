import { isHttpError } from "@sveltejs/kit";
import { untrack } from "svelte";
import { askRun, askTurn, paths, type RequestPage, previewRows } from "#lib/api/client.ts";
import type { Turn, TurnDetail } from "#lib/api/schema.ts";

interface Source {
  readonly turn: Turn;
  readonly address: string;
  readonly live: boolean;
}

interface Result {
  address: string;
  revision: string;
  statuses: Turn["statuses"];
  /** How many callbacks the turn has. The value holds only the first. */
  callbacks: number;
  value: TurnDetail;
  page: RequestPage;
}

/** Loads a turn's calls, outputs, callbacks and one page of its requests once the turn comes near the view. */
export class TurnLoader {
  /** The requests to show. The result keeps the page it was loaded for. */
  page = $state.raw<RequestPage>({ first: 0, limit: previewRows, errorsOnly: false });

  readonly #source: Source;
  /** Whether the turn is near the view now, and whether it ever was. */
  #near = $state(false);
  #reached = $state(false);
  #retries = $state(0);
  /** Whether the next load starts by itself after a failed one. */
  #automatic = false;
  #result = $state.raw<Result>();
  /** Why a load failed, and whether the server's next answer may start another one. */
  #failure = $state.raw<{ url: string; message: string; again: boolean }>();

  // A live run brings new objects every second. Only a changed value here may load the turn again.
  readonly #address = $derived.by(() => this.#source.address);
  readonly #revision = $derived.by(() => this.#source.turn.revision);
  readonly #live = $derived.by(() => this.#source.live);
  /** A turn's address lies below its run's, which the page asks for again and again. */
  readonly #run = $derived(this.#address.replace(/\/turns\/\d+$/, ""));
  readonly #url = $derived(paths.page(this.#address, this.#revision, this.page));

  /** What loaded last. While the run is live, it stays until its newer revision arrives. */
  readonly current = $derived(
    this.#result?.address === this.#address && (this.#live || this.#result.revision === this.#revision)
      ? this.#result
      : undefined,
  );
  /** Why the turn could not load. */
  readonly message = $derived(this.#failure?.url === this.#url ? this.#failure.message : undefined);
  /** Whether another page of requests is on its way. */
  readonly loading = $derived(this.current?.page !== this.page && !this.message);

  /** `source` needs getters, so that the loader sees changes. */
  constructor(source: Source) {
    this.#source = source;
    $effect(() => {
      if (!this.#reached) return;
      void this.#retries;
      return this.#load();
    });
    // Runs after every answer for the run, and when the turn comes near the view.
    $effect(() => {
      const away = askRun.stale(this.#run) !== null;
      const near = this.#near;
      untrack(() => this.#recover(away, near));
    });
  }

  /** Attach to the turn's element. `root` is the element that scrolls, or null for the window. */
  watch = (root: HTMLElement | null) => (element: HTMLElement) => {
    const observer = new IntersectionObserver(
      (entries) => {
        this.#near = entries.at(-1)?.isIntersecting ?? false;
        this.#reached ||= this.#near;
      },
      { root, rootMargin: "1500px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  };

  retry = () => {
    this.#retries++;
  };

  /**
   * Loads a failed turn again once the server answers. A turn that fails even then waits for Retry or for the end
   * of the next outage, and turns away from the view wait until they come near, so they do not all ask at once.
   */
  #recover(away: boolean, near: boolean) {
    const failure = this.#failure;
    if (failure?.url !== this.#url) return;
    if (away) this.#failure = { ...failure, again: true };
    else if (near && failure.again) {
      this.#failure = { ...failure, again: false };
      this.#automatic = true;
      this.#retries++;
    }
  }

  #load() {
    const automatic = this.#automatic;
    this.#automatic = false;
    const url = this.#url;
    const snapshot = {
      address: this.#address,
      revision: this.#revision,
      page: this.page,
      statuses: untrack(() => this.#source.turn.statuses),
      callbacks: untrack(() => this.#source.turn.callbacks),
    };
    const live = this.#live;
    let gone = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async (again: boolean) => {
      try {
        const value = await askTurn(fetch, url);
        if (!gone) {
          this.#result = { ...snapshot, value };
          this.#failure = undefined;
        }
      } catch (error) {
        if (gone) return;
        if (live && !again && (isHttpError(error, 404) || isHttpError(error, 409))) {
          timer = setTimeout(() => void load(true), 500);
          return;
        }
        this.#failure = {
          url,
          again: !automatic,
          message: isHttpError(error, 404) ? "Turn not found" : "Turn unavailable",
        };
      }
    };
    void load(false);
    return () => {
      clearTimeout(timer);
      gone = true;
    };
  }
}
