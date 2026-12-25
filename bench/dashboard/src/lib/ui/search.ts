/** Tests whether a text holds every word of `query`, in any order and case. An empty query fits every text. */
export function matcher(query: string) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return (text: string) => {
    const lower = text.toLowerCase();
    return words.every((word) => lower.includes(word));
  };
}
