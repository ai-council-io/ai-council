import { test, expect, type Locator } from '@playwright/test'
import { firstProjectId, serveLongTasks, LONG_NAME } from './lib/workspace-tasks'

// --------------------------------------------------------------------------- #
// A long task stays inside the list that draws it.                            #
//                                                                             #
// 2026-10-21, in Chrome: the owner said tasks in the workspace list ran off   #
// the edge and could not be read. Measured: the row link was `flex-1` with no #
// `min-w-0`, so `truncate` never applied — a long name made every row 835 px  #
// wide in a 255 px list, and the MR badges were drawn at 778–1059 px past a   #
// list ending at 479 px, where nobody could see them. vitest applies no CSS,  #
// so only a browser can say this.                                             #
//                                                                             #
// The tasks are SUBSTITUTED (lib/workspace-tasks.ts): the defect needs a name #
// longer than the list, and a stand's own tasks are as long as people made    #
// them. Seen red on the container built before the fix. The hub is measured #
// on a phone (mobile.spec.ts): on a desktop it never overflowed — `truncate` #
// already gives its text a zero minimum width — and a check that cannot go   #
// red there would prove nothing.                                             #
// --------------------------------------------------------------------------- #

async function measure(list: Locator) {
  return list.evaluate((box) => {
    const edge = box.getBoundingClientRect().right
    const parts = Array.from(
      box.querySelectorAll('[data-branch] a, [data-branch] span, [data-branch] [data-testid^="workspace-sidebar-mr-"]'),
    )
    return {
      sideways: box.scrollWidth - box.clientWidth,
      examined: parts.length,
      pastTheEdge: parts
        .filter((el) => el.getBoundingClientRect().right > edge + 1)
        .map((el) => `${el.tagName.toLowerCase()} "${(el.textContent ?? '').slice(0, 40)}" ends at ${Math.round(el.getBoundingClientRect().right)} > ${Math.round(edge)}`),
    }
  })
}

test.describe('Workspace lists', () => {
  test('a long task name and its MR badges stay inside the task list', async ({ page, request }) => {
    const projectId = await firstProjectId(request)
    test.skip(!projectId, 'the smoke admin sees no project — there is nothing to attach a task to')
    await serveLongTasks(page, projectId!)

    await page.goto('/workspace')
    const list = page.getByRole('navigation', { name: 'Workspace projects' })
    // The state the measurement is about must be on screen first: both MR badges
    // of the long task, which only render once its project group is open.
    await expect(list.getByText(LONG_NAME)).toHaveCount(1)
    await expect(list.locator('[data-testid^="workspace-sidebar-mr-"]')).toHaveCount(2)

    const found = await measure(list)
    expect(found.examined, 'nothing of the task rows was measured').toBeGreaterThan(3)
    expect(found.pastTheEdge).toEqual([])
    expect(found.sideways, 'the task list scrolls sideways').toBe(0)
  })
})
