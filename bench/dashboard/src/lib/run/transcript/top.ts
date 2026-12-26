/** The first item that still reaches below `edge`, from items in page order. */
export function topItem<T extends { bottom: number }>(items: T[], edge: number) {
  return items.find((item) => item.bottom > edge) ?? items.at(-1);
}
