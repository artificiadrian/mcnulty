class Connection {
  lost = $state(false);
  /** When the server last answered. */
  answered = $state<number | null>(null);
}

export const connection = new Connection();
