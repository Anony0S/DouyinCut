// Forms using novalidate still enforce the field constraints, without native popups.
export function validateForm(event: Event): boolean {
  const form = event.currentTarget as HTMLFormElement
  if (form.checkValidity()) return true
  // Includes controls linked by form="…" outside the form element.
  for (const field of form.elements) {
    if (field instanceof HTMLElement && field.matches('input:invalid, textarea:invalid, select:invalid')) {
      field.focus()
      break
    }
  }
  return false
}
