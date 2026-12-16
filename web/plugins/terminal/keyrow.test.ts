import { expect, test } from 'bun:test'
import { focusAfterKey, focusOnOpen } from './keyrow.ts'
import { toKey } from './client.tsx'

test("a tap on the key row never focuses the terminal's box, so the phone's keyboard stays as it was", () => {
  expect(focusAfterKey('touch')).toBe(false)
  expect(focusAfterKey('pen')).toBe(false)
  // a mouse click, or Enter on the button: the box takes the keys, as before
  expect(focusAfterKey('mouse')).toBe(true)
  expect(focusAfterKey('')).toBe(true)
})

test('the keyboard sends the same shifted arrows as the phone keys', () => {
  const event = { ctrlKey: false, altKey: false, metaKey: false, shiftKey: true }
  expect(toKey({ ...event, key: 'ArrowLeft' })).toEqual({ keys: ['shift+left'] })
  expect(toKey({ ...event, key: 'ArrowRight' })).toEqual({ keys: ['shift+right'] })
  expect(toKey({ ...event, key: 'ArrowLeft', shiftKey: false })).toEqual({ keys: ['left'] })
  expect(toKey({ ...event, key: 'Tab' })).toEqual({ keys: ['shift+tab'] })
})

test('only an agent terminal on a non-touch desktop takes focus on open', () => {
  expect(focusOnOpen(false, false, false)).toBe(true)
  expect(focusOnOpen(false, true, false)).toBe(false)
  expect(focusOnOpen(false, false, true)).toBe(false)
  expect(focusOnOpen(false, true, true)).toBe(false)
  expect(focusOnOpen(true, false, false)).toBe(false)
})
