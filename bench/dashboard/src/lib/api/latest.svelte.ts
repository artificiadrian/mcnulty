import { untrack } from "svelte";
import { follow } from "./follow";

/** What to ask the server for. */
export interface Question {
  /** Names what is asked for, such as one page of a list. Another subject is asked for at once. */
  subject: string;
  /** Names its state. Another version of the same subject waits for the answer that is on its way. */
  version: string;
  url: string;
}

/** The latest answer to a question whose subject keeps changing. It stays until the next one arrives. */
export class Latest<T> {
  readonly #source: () => Question | null;
  readonly #subject = $derived.by(() => this.#source()?.subject);
  readonly #version = $derived.by(() => this.#source()?.version);
  #answer = $state.raw<{ subject: string; version: string; data: T }>();
  /** The subject whose last question failed. */
  #failure = $state<string>();
  #retries = $state(0);
  #following: ReturnType<typeof follow> | undefined;

  readonly data = $derived(this.#answer?.data);
  /** The version that `data` has. */
  readonly version = $derived(this.#answer?.version);
  readonly failed = $derived(this.#failure !== undefined && this.#failure === this.#subject);
  /** Whether `data` is missing or answers an earlier subject. */
  readonly loading = $derived(
    !this.failed && this.#subject !== undefined && this.#answer?.subject !== this.#subject,
  );

  /** Create it in a component. While `source` returns null, nothing is asked. */
  constructor(
    ask: (fetch: typeof globalThis.fetch, url: string) => Promise<T>,
    source: () => Question | null,
  ) {
    this.#source = source;
    $effect(() => {
      void this.#retries;
      const subject = this.#subject;
      if (subject === undefined) return;
      let gone = false;
      const following = follow(async (version) => {
        const url = untrack(() => this.#source()?.url);
        if (url === undefined) return;
        try {
          const data = await ask(fetch, url);
          if (gone) return;
          this.#answer = { subject, version, data };
          this.#failure = undefined;
        } catch {
          if (!gone) this.#failure = subject;
        }
      });
      this.#following = following;
      return () => {
        gone = true;
        following.stop();
      };
    });
    $effect(() => {
      void this.#retries;
      if (this.#subject !== undefined && this.#version !== undefined) this.#following?.want(this.#version);
    });
  }

  retry = () => {
    this.#retries++;
  };
}
