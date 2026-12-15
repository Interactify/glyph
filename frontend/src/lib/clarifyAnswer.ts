// A clarify answer is submittable when it has non-whitespace content.
export function canSubmitAnswer(text: string): boolean {
  return text.trim().length > 0
}
