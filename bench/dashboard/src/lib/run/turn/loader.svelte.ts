import { isHttpError } from "@sveltejs/kit";
import { untrack } from "svelte";
import { askTurn, paths, type RequestPage, previewRows } from "#lib/api/client.ts";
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
  value: TurnDetail;
  page: RequestPage;
}

/** Loads a turn's calls, outputs and one page of its requests once the turn comes near the view. */
export class TurnLoader {
  /** The requests to show. The result keeps the page it was loaded for. */
  page = $state.raw<RequestPage>({ first: 0, limit: previewRows, errorsOnly: false });

  readonly #source: Source;
  #near = $state(false);
  #retries = $state(0);
  #result = $state.raw<Result>();
  #failure = $state.raw<{ url: string; message: string }>();

  // A live run brings new objects every second. Only a changed value here may load the turn again.
  readonly #address = $derived.by(() => this.#source.address);
  readonly #revision = $derived.by(() => this.#source.turn.revision);
  readonly #live = $derived.by(() => this.#source.live);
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
      if (!this.#near) return;
      void this.#retries;
      return this.#load();
    });
  }

  /** Attach to the turn's element. `root` is the element that scrolls, or null for the window. */
  watch = (root: HTMLElement | null) => (element: HTMLElement) => {
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        this.#near = true;
        observer.disconnect();
      },
      { root, rootMargin: "1500px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  };

  retry = () => {
    this.#retries++;
  };

  #load() {
    const url = this.#url;
    const snapshot = {
      address: this.#address,
      revision: this.#revision,
      page: this.page,
      statuses: untrack(() => this.#source.turn.statuses),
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
