import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

/**
 * A place for the focus to go once the screen has changed. A confirmation gives the focus back
 * to the button that opened it, but a withdrawal or a removal takes that button away; the
 * keyboard then starts again from the section's heading, not from the top of the page.
 */
export function useFocusLater<T extends HTMLElement>(): [RefObject<T | null>, () => void] {
  const target = useRef<T>(null);
  const [asked, setAsked] = useState(0);
  // An effect runs after the dialog has closed and tried to give the focus back itself.
  useEffect(() => {
    if (asked > 0) target.current?.focus();
  }, [asked]);
  const ask = useCallback(() => setAsked((n) => n + 1), []);
  return [target, ask];
}
