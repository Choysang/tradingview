import type { KeyboardEvent } from 'react';

/**
 * WCAG/ARIA roving keyboard navigation for horizontal `[role="tablist"]` containers.
 * Handles ArrowRight, ArrowLeft, Home, and End across all enabled `[role="tab"]` buttons,
 * focusing and activating the target tab without duplicating handlers per page.
 */
export function handleTabListKeyDown(e: KeyboardEvent<HTMLElement>): void {
  if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft' && e.key !== 'Home' && e.key !== 'End') {
    return;
  }
  const tabs = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]:not(:disabled)'));
  if (tabs.length < 2) return;
  const active = document.activeElement as HTMLButtonElement | null;
  const cur = active ? tabs.indexOf(active) : tabs.findIndex((t) => t.getAttribute('aria-selected') === 'true');
  if (cur < 0) return;
  let next = cur;
  if (e.key === 'ArrowRight') next = (cur + 1) % tabs.length;
  else if (e.key === 'ArrowLeft') next = (cur - 1 + tabs.length) % tabs.length;
  else if (e.key === 'Home') next = 0;
  else if (e.key === 'End') next = tabs.length - 1;
  if (next === cur) return;
  e.preventDefault();
  const target = tabs[next];
  if (target) {
    target.focus();
    target.click();
  }
}
