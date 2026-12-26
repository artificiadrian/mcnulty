/** The widths at which a column disappears. The head and each row must agree, or the cells shift. */
export const hidden = {
  repeated: "max-xl:hidden",
  time: "max-2xl:hidden",
  cost: "max-xl:hidden",
  down: "max-xl:hidden",
} as const;

/** What stands beside the mark of each attempt. The column with the attempts takes its width from it. */
export function besideMark(repeat: number) {
  // Four attempts with their endings would crowd out the other columns.
  return { strip: repeat <= 4, ending: repeat <= 3 };
}
