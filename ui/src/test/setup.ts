import '@testing-library/jest-dom/vitest'


// jsdom doesn't implement pointer-capture APIs that Radix UI uses to
// drive its DropdownMenu / Popover triggers. Without these stubs, a
// `fireEvent.click(trigger)` from a test never actually opens the menu
// because Radix bails inside its own pointer-event handler and the
// trigger's `onClick` short-circuits via `event.preventDefault()`.
//
// Polyfilling on HTMLElement.prototype keeps every test file working
// with plain `fireEvent` — we don't pull in `@testing-library/user-event`
// just to coax Radix through one event.
//
// Refs:
// - https://github.com/radix-ui/primitives/issues/1822
// - https://github.com/jsdom/jsdom/issues/3729
if (typeof HTMLElement !== 'undefined') {
  // Cast to a minimal indexable shape so we can install missing methods
  // without TypeScript narrowing the prototype to `never` on the
  // negated `in` check.
  const proto = HTMLElement.prototype as unknown as Record<string, unknown>
  if (!('hasPointerCapture' in proto)) {
    proto.hasPointerCapture = () => false
  }
  if (!('releasePointerCapture' in proto)) {
    proto.releasePointerCapture = () => {}
  }
  if (!('setPointerCapture' in proto)) {
    proto.setPointerCapture = () => {}
  }
  // Radix DropdownMenu schedules a `scrollIntoView` on the focused item
  // when the menu opens. jsdom doesn't ship the method on HTMLElement.
  if (!('scrollIntoView' in proto)) {
    proto.scrollIntoView = () => {}
  }
}

// jsdom doesn't ship ResizeObserver. ChatStream uses it for sticky-bottom
// scroll detection; tests only need a no-op so the effect doesn't throw.
//
// What this stub does NOT do, stated here because it is invisible from the
// name: it never DELIVERS a resize. jsdom lays nothing out, so there are no
// real box sizes to report; any behaviour that only happens when the callback
// fires (ChatStream sticking to the bottom as content grows) is therefore
// unexercised in vitest and has to be checked in a browser.
if (typeof globalThis.ResizeObserver === 'undefined') {
  class ResizeObserverStub {
    observe() {
      // Deliberately empty: recording the target would buy nothing, since
      // nothing in this stub ever produces an entry to hand back.
    }

    unobserve() {
      // Deliberately empty: the mirror of `observe`, which registers nothing.
    }

    disconnect() {
      // Deliberately empty: there is no subscription and no timer to tear
      // down. It exists so a component's cleanup can call it unconditionally.
    }
  }
  globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver
}
