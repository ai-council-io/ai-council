import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import {
  usePublishFinding,
  usePublishPlan,
  type LineCommentOutcome,
  type PostState,
  type PublishedComment,
} from '../api/use-publish-review'
import type { ReviewFinding } from '../api/use-review-state'
import type { ReviewProvenance } from '../lib/review-comment'
import { PublishAction, PublishNote } from './PublishFindingsControl'

/** Whoever the project chose — a fixture's input, not a default the page knows. */
const REVIEWER = 'claude-sonnet-5'

/**
 * Publishing puts text into somebody else's merge request, so the assertions
 * here are about things a screenshot cannot check.
 *
 * **The preview IS the payload.** Asserted by driving the controls and comparing
 * what was SENT against what the dialog RENDERED — never by calling the composer
 * twice. Two calls of one pure function agree even when the component sends
 * something else entirely, so that test would pass on the defect it exists to
 * forbid.
 *
 * **Nothing goes out on the first click.** The first click opens the dialog that
 * shows the comment; only the dialog's own button sends it.
 *
 * **Each finding goes where the forge can place it** (ADR-162): on its line when
 * the review says it can go there and the merge request still shows the commit the
 * review judged, in the note otherwise — with the reason beside it, in the text
 * that is sent. The place itself is never sent: the server reads it from the
 * stored review.
 *
 * **Three empties do not read alike.** "no forge", "the forge refused" and "no
 * merge request open" all end with no button; only the middle one is a credential
 * somebody must repair, and drawing them the same way sends a person to open a
 * merge request that already exists.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPost = vi.mocked(apiClient.post)

const PROJECT = '11111111-1111-1111-1111-111111111111'
/** What the stored review names — the comment carries it into the merge request. */
const PROVENANCE = { reviewedSha: '675321f0c1d2e3f4', reviewerModel: REVIEWER }
const BRANCH = 'feat/deep/name'
const REPO = '22222222-2222-2222-2222-222222222222'

/** Two of the review's own reasons, verbatim from `domain/line_placement.py`. */
// The server's own sentence for a quote on the removed side (`Unplaceable.ONLY_REMOVED`, ADR-171).
const REMOVED_SIDE = 'the code it quotes is on the removed side, so there is no new line to comment on'
const NOT_ADDED =
  "it is on a line this change did not add, and a comment there needs the line's old " +
  'number, which the review does not keep'

const A_FINDING: ReviewFinding = {
  rule: 'no-bare-except',
  judgement: 'This swallows the cause.',
  places: [{ file_path: 'services/x/y.py', line: 42 }],
  // The review's answer: this one can hang on its line. Produced by
  // `not_on_a_line_because` and carried by the gateway (both pinned where they live).
  not_on_a_line_because: '',
  severity: 'high',
  category: 'error-handling',
  suggestion: 'Log the exception before degrading.',
  reasoning: 'A generic status with no log leaves nothing to diagnose from.',
  fingerprint: 'a'.repeat(64),
  second_pass: 'performed',
  title: 'Bare except swallows the cause',
  excerpt: null,
  dismissal: null,
}

const OTHER_FINDING: ReviewFinding = {
  ...A_FINDING,
  judgement: 'This retries a write with no idempotency key.',
  places: [{ file_path: 'services/x/z.py', line: 7 }],
  fingerprint: 'b'.repeat(64),
  title: 'Write retried without a key',
}

/** The same two, as findings the review keeps off lines — they go in the note. */
const IN_NOTE: ReviewFinding = { ...A_FINDING, not_on_a_line_because: NOT_ADDED }
const OTHER_IN_NOTE: ReviewFinding = { ...OTHER_FINDING, not_on_a_line_because: NOT_ADDED }

/** The two pieces composed the way the review panel composes them. */
function Harness({
  findings,
  provider,
  providerRepoId,
  mayPublish,
  provenance,
}: {
  findings: ReviewFinding[]
  provider: string
  providerRepoId: string
  mayPublish: boolean
  provenance: ReviewProvenance
}) {
  const plan = usePublishPlan({
    projectId: PROJECT, branch: BRANCH, findings, provider, providerRepoId, provenance,
  })
  const publish = usePublishFinding()
  return (
    <>
      <PublishAction
        projectId={PROJECT}
        repoId={REPO}
        provider={provider}
        providerRepoId={providerRepoId}
        plan={plan}
        publish={publish}
        mayPublish={mayPublish}
      />
      <PublishNote branch={BRANCH} plan={plan} publish={publish} mayPublish={mayPublish} />
    </>
  )
}

function renderControl(
  props: Partial<{
    findings: ReviewFinding[]
    provider: string
    providerRepoId: string
    mayPublish: boolean
    provenance: ReviewProvenance
  }> = {},
) {
  // The app's OWN defaults, for the reason the run control's tests give: a
  // client fresher than production hides a class of defect outright.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={client}>
      <Harness
        findings={props.findings ?? [A_FINDING]}
        provider={props.provider ?? 'gitlab'}
        providerRepoId={props.providerRepoId ?? '42'}
        mayPublish={props.mayPublish ?? true}
        provenance={props.provenance ?? PROVENANCE}
      />
    </QueryClientProvider>,
  )
}

const OUR_MR = {
  provider_mr_id: '88',
  number: 12,
  title: 'Add the thing',
  source_branch: BRANCH,
  target_branch: 'main',
  web_url: 'https://forge/mr/12',
  // The commit the review judged: nothing has been pushed since.
  head_sha: PROVENANCE.reviewedSha,
}

/**
 * The forge answers with one merge request whose source branch is ours, and its
 * journal holds `held` — by URL, because the control asks two different things.
 */
function forgeHasOurMergeRequest(
  held: string[] = [],
  journal?: Error,
  mr: typeof OUR_MR = OUR_MR,
) {
  mockedGet.mockImplementation((async (url: string) => {
    if (url.includes('/review-comments')) {
      if (journal) throw journal
      return {
        data: {
          published: held.map((fingerprint) => ({
            fingerprint,
            provider_note_id: '33295',
            author_username: 'owner',
            published_at_seconds: 1788307200,
          })),
        },
      }
    }
    return { data: { merge_requests: [mr] } }
  }) as never)
}

/** The gateway's answer, in its whole wire shape (`PublishFindingResponse`). */
function answered(overrides: Partial<PublishedComment> = {}) {
  const data: PublishedComment = {
    provider_note_id: '',
    author_username: 'someone',
    created_at_seconds: null,
    recorded: [],
    line_comments: [],
    note_state: '',
    note_reason: '',
    ...overrides,
  }
  return { data } as never
}

/** A lone note, posted. */
function published(recorded: string[]) {
  return answered({
    provider_note_id: 'note-1',
    // Seconds, from the real wire shape — a string here is what let the
    // gateway ship a schema that 500'd on every successful publish.
    created_at_seconds: 1788307200,
    recorded,
  })
}

function onItsLine(fingerprint: string, state: PostState, extra: Partial<LineCommentOutcome> = {}) {
  return {
    fingerprint, state, provider_note_id: state === 'posted' ? `n-${fingerprint[0]}` : '',
    published_at_seconds: null, reason: '', ...extra,
  }
}

/** Press the page's button and return the dialog it opened. */
async function openDialog(name: RegExp) {
  fireEvent.click(await screen.findByRole('button', { name }))
  return screen.findByRole('dialog')
}

interface Sent {
  body: string
  fingerprints: string[]
  line_comments: { fingerprint: string; body: string }[]
  repo_id: string
  branch: string
}

function sentBody(call = 0): Sent {
  const [, sent] = mockedPost.mock.calls[call] as [string, Sent]
  return sent
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('what goes out is what was shown', () => {
  it('sends EXACTLY the note the dialog showed, with the findings it carries', async () => {
    forgeHasOurMergeRequest()
    mockedPost.mockResolvedValue(published([A_FINDING.fingerprint]))
    renderControl({ findings: [IN_NOTE] })

    const dialog = await openDialog(/publish 1 to !12/i)
    const previewEl = within(dialog).getByTestId('publish-preview')
    // `textContent` CONCATENATES every descendant with no separator. If the
    // preview were built from elements it would silently lose the newlines the
    // payload has, and the comparison below would match two strings mangled the
    // same way. One text node is what makes the equality exact.
    expect(previewEl.childNodes.length).toBe(1)
    expect(previewEl.childNodes[0].nodeType).toBe(Node.TEXT_NODE)
    const preview = previewEl.textContent ?? ''
    expect(preview).toContain('\n')
    expect(preview).toMatch(/AI Council review/)

    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalled())
    const sent = sentBody()
    expect(sent.body).toBe(preview)
    expect(sent.body).toContain('services/x/y.py:42')
    expect(sent.body).toContain('Log the exception before degrading.')
    expect(sent.fingerprints).toEqual([A_FINDING.fingerprint])
    // The finding goes out under its own name, and the review under the commit and
    // model the stored state recorded — what the reader approves is what they get.
    expect(sent.body).toContain('**1. Bare except swallows the cause**')
    expect(sent.body).toContain(`_Reviewed at \`675321f0\` by ${REVIEWER}._`)
    // Beside the finding, in the text that is sent: why it is not on its line.
    expect(sent.body).toContain(`_Not on its line: ${NOT_ADDED}._`)
    expect(sent.line_comments).toEqual([])
  })

  it('sends EXACTLY the text shown for each line comment — and no place', async () => {
    forgeHasOurMergeRequest()
    mockedPost.mockResolvedValue(answered({
      line_comments: [onItsLine('a'.repeat(64), 'posted'), onItsLine('b'.repeat(64), 'posted')],
    }))
    renderControl({ findings: [A_FINDING, OTHER_FINDING] })

    const dialog = await openDialog(/publish 2 to !12/i)
    const shown = within(dialog).getAllByTestId('line-comment-preview').map((el) => {
      // One text node each, for the reason the note's preview has one.
      expect(el.childNodes.length).toBe(1)
      return { fingerprint: el.getAttribute('data-fingerprint'), body: el.textContent ?? '' }
    })
    expect(within(dialog).queryByTestId('publish-preview')).toBeNull()
    expect(within(dialog).getByText('services/x/y.py:42')).toBeTruthy()
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalled())
    const sent = sentBody()
    expect(sent.line_comments).toEqual(shown)
    expect(sent.line_comments[0].body).toContain('**Bare except swallows the cause**')
    // Where each hangs is read by the server from the stored review, never sent.
    for (const comment of sent.line_comments) {
      expect(Object.keys(comment).sort()).toEqual(['body', 'fingerprint'])
    }
    expect(sent.body).toBe('')
    expect(sent.fingerprints).toEqual([])
    expect(sent.repo_id).toBe(REPO)
    expect(sent.branch).toBe(BRANCH)
  })

  it('does not publish on the first click, even a checked finding', async () => {
    forgeHasOurMergeRequest()
    renderControl()

    await openDialog(/publish 1 to !12/i)

    expect(mockedPost).not.toHaveBeenCalled()
  })

  it('warns before sending a finding the second pass did not check, and says why', async () => {
    forgeHasOurMergeRequest()
    renderControl({ findings: [{ ...A_FINDING, second_pass: '' }] })

    const dialog = await openDialog(/publish 1 to !12/i)

    expect(mockedPost).not.toHaveBeenCalled()
    expect(within(dialog).getByText(/stored before the check was recorded/i)).toBeTruthy()
    expect(within(dialog).getByRole('button', { name: /publish anyway/i })).toBeTruthy()
  })

  it('a checked finding is not warned about — the control', async () => {
    forgeHasOurMergeRequest()
    renderControl()

    const dialog = await openDialog(/publish 1 to !12/i)

    expect(within(dialog).queryByText(/checked by the second pass/i)).toBeNull()
    expect(within(dialog).queryByRole('button', { name: /publish anyway/i })).toBeNull()
  })

  it('names a pass that was asked and did not answer apart from one never configured', async () => {
    forgeHasOurMergeRequest()
    renderControl({
      findings: [
        { ...A_FINDING, second_pass: 'not_performed' },
        { ...OTHER_FINDING, second_pass: 'skipped' },
      ],
    })

    const dialog = await openDialog(/publish 2 to !12/i)

    const why = within(dialog).getByText(/checked by the second pass/i).textContent ?? ''
    expect(why).toContain('asked for and did not answer')
    expect(why).toContain('no second pass is configured')
  })

  it('a refusal stays in the dialog with its cause, and nothing is claimed sent', async () => {
    forgeHasOurMergeRequest()
    mockedPost.mockRejectedValue(new Error('the forge is down'))
    renderControl()

    const dialog = await openDialog(/publish 1 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    expect(await within(dialog).findByText(/Nothing was published — the forge is down/)).toBeTruthy()
    expect(screen.queryByText(/Published 1 to/i)).toBeNull()
  })
})

describe('each finding goes where it can be placed (ADR-162)', () => {
  it('a finding the review keeps off lines goes in the note, with the review’s reason', async () => {
    forgeHasOurMergeRequest()
    const whole = { ...OTHER_FINDING, places: [], not_on_a_line_because: REMOVED_SIDE }
    renderControl({ findings: [A_FINDING, whole] })

    const dialog = await openDialog(/publish 2 to !12/i)

    const lines = within(dialog).getAllByTestId('line-comment-preview')
    expect(lines.map((el) => el.getAttribute('data-fingerprint'))).toEqual([A_FINDING.fingerprint])
    const note = within(dialog).getByTestId('publish-preview').textContent ?? ''
    expect(note).toContain(`_Not on its line: ${REMOVED_SIDE}._`)
    expect(note).toContain('1 more is a comment on its line')
    expect(note).not.toContain('Bare except swallows the cause')
  })

  it('a merge request with commits the review has not seen puts every finding in the note', async () => {
    forgeHasOurMergeRequest([], undefined, { ...OUR_MR, head_sha: 'deadbeefcafe0000' })
    renderControl({ findings: [A_FINDING] })

    const dialog = await openDialog(/publish 1 to !12/i)

    expect(within(dialog).queryAllByTestId('line-comment-preview')).toEqual([])
    expect(within(dialog).getByTestId('publish-preview').textContent).toContain(
      '_Not on its line: !12 has commits the review has not seen — review again to put it on its line._',
    )
  })

  it('an abbreviated head that names the reviewed commit still places the finding — the control', async () => {
    forgeHasOurMergeRequest([], undefined, { ...OUR_MR, head_sha: PROVENANCE.reviewedSha.slice(0, 8) })
    renderControl({ findings: [A_FINDING] })

    const dialog = await openDialog(/publish 1 to !12/i)

    expect(within(dialog).getAllByTestId('line-comment-preview')).toHaveLength(1)
  })

  it('a review that recorded no commit places nothing on a line, and says why', async () => {
    forgeHasOurMergeRequest()
    renderControl({ findings: [A_FINDING], provenance: { ...PROVENANCE, reviewedSha: '' } })

    const dialog = await openDialog(/publish 1 to !12/i)

    expect(within(dialog).queryAllByTestId('line-comment-preview')).toEqual([])
    expect(within(dialog).getByTestId('publish-preview').textContent).toContain(
      '_Not on its line: the review did not record which commit it judged._',
    )
  })
})

describe('what the forge did with each comment', () => {
  it('a full success closes the dialog and says where each finding went', async () => {
    forgeHasOurMergeRequest()
    mockedPost.mockResolvedValue(answered({
      provider_note_id: 'note-2',
      recorded: [OTHER_IN_NOTE.fingerprint],
      line_comments: [onItsLine(A_FINDING.fingerprint, 'posted')],
      note_state: 'posted',
    }))
    renderControl({ findings: [A_FINDING, OTHER_IN_NOTE] })

    const dialog = await openDialog(/publish 2 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    const said = screen.getByText(/Published 2 to/i).textContent ?? ''
    expect(said).toContain('1 on its line')
    expect(said).toContain('1 in note note-2')
  })

  it('a line the forge refused is named in its words, and can go in a note through a new preview', async () => {
    forgeHasOurMergeRequest()
    const refusal =
      "the forge would not place the comment on that line: line_code can't be blank"
    mockedPost.mockResolvedValueOnce(answered({
      line_comments: [onItsLine(A_FINDING.fingerprint, 'refused', { reason: refusal })],
    }))
    mockedPost.mockResolvedValueOnce(published([A_FINDING.fingerprint]))
    renderControl({ findings: [A_FINDING] })

    const dialog = await openDialog(/publish 1 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    expect(await within(dialog).findByText(new RegExp(refusal.slice(-30)))).toBeTruthy()
    expect(mockedPost).toHaveBeenCalledTimes(1)
    fireEvent.click(within(dialog).getByRole('button', { name: /post it in a note/i }))

    // A NEW preview, and nothing sent until its own button is pressed.
    const note = within(dialog).getByTestId('publish-preview').textContent ?? ''
    expect(note).toContain(`_Not on its line: ${refusal}._`)
    expect(mockedPost).toHaveBeenCalledTimes(1)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledTimes(2))
    const second = sentBody(1)
    expect(second.body).toBe(note)
    expect(second.fingerprints).toEqual([A_FINDING.fingerprint])
    expect(second.line_comments).toEqual([])
  })

  it('a comment the forge did not confirm is not called posted, and the rest are named as not sent', async () => {
    forgeHasOurMergeRequest()
    mockedPost.mockResolvedValue(answered({
      line_comments: [
        onItsLine(A_FINDING.fingerprint, 'unconfirmed', {
          reason: 'the forge did not confirm it (timeout); it may have landed',
        }),
        onItsLine(OTHER_FINDING.fingerprint, 'not_attempted', {
          reason: 'an earlier comment could not be confirmed, so the rest were not sent',
        }),
      ],
    }))
    renderControl({ findings: [A_FINDING, OTHER_FINDING] })

    const dialog = await openDialog(/publish 2 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    expect(await within(dialog).findByText(/it may have landed/)).toBeTruthy()
    expect(within(dialog).getByText(/so the rest were not sent/)).toBeTruthy()
    // Only a refusal proves nothing was created; an unconfirmed one is not re-offered.
    expect(within(dialog).queryByRole('button', { name: /in a note/i })).toBeNull()
    expect(screen.queryByText(/Published \d/i)).toBeNull()
  })
})

describe('the merge request is the journal', () => {
  it('previews and publishes only what the merge request does not hold', async () => {
    forgeHasOurMergeRequest([A_FINDING.fingerprint])
    mockedPost.mockResolvedValue(published([OTHER_FINDING.fingerprint]))
    renderControl({ findings: [IN_NOTE, OTHER_IN_NOTE] })

    expect(
      (await screen.findByText(/1 of these findings is already on !12/i)).textContent,
    ).toContain('33295')
    const dialog = await openDialog(/publish 1 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalled())
    const sent = sentBody()
    expect(sent.fingerprints).toEqual([OTHER_FINDING.fingerprint])
    expect(sent.body).toContain('services/x/z.py:7')
    expect(sent.body).not.toContain('services/x/y.py:42')
  })

  it('offers the merge request itself when it already holds every finding', async () => {
    forgeHasOurMergeRequest([A_FINDING.fingerprint])
    renderControl()

    expect(await screen.findByText(/Every finding of this review is already on !12/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
    expect(screen.getByRole('link', { name: /open !12/i }).getAttribute('href')).toBe(OUR_MR.web_url)
  })

  it('a journal that could not be read offers nothing and says why', async () => {
    forgeHasOurMergeRequest([], new Error('the viewer has no GitLab connection'))
    renderControl()

    const refused = await screen.findByText(/Could not read what !12 already holds/i)
    expect(refused.textContent).toContain('no GitLab connection')
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
    expect(screen.queryByRole('link', { name: /open !12/i })).toBeNull()
  })

  it('after publishing, the merge request is read again and offers nothing twice', async () => {
    let held: string[] = []
    mockedGet.mockImplementation((async (url: string) =>
      url.includes('/review-comments')
        ? {
            data: {
              published: held.map((fingerprint) => ({
                fingerprint, provider_note_id: 'note-1', author_username: 'someone',
                published_at_seconds: 1788307200,
              })),
            },
          }
        : { data: { merge_requests: [OUR_MR] } }) as never)
    mockedPost.mockImplementation((async () => {
      held = [A_FINDING.fingerprint]
      return answered({ line_comments: [onItsLine(A_FINDING.fingerprint, 'posted')] })
    }) as never)
    renderControl()

    const dialog = await openDialog(/publish 1 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    expect(await screen.findByText(/Every finding of this review is already on !12/i)).toBeTruthy()
    expect(screen.getByText(/Published 1 to/i).textContent).toContain('on its line')
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
  })

  it('a refusal because the merge request already held it rereads the journal', async () => {
    let held: string[] = []
    mockedGet.mockImplementation((async (url: string) =>
      url.includes('/review-comments')
        ? {
            data: {
              published: held.map((fingerprint) => ({
                fingerprint, provider_note_id: '33301', author_username: 'colleague',
                published_at_seconds: null,
              })),
            },
          }
        : { data: { merge_requests: [OUR_MR] } }) as never)
    // Another tab published first: the server refuses, and the journal now holds it.
    mockedPost.mockImplementation((async () => {
      held = [A_FINDING.fingerprint]
      throw new Error('1 of these findings is already on the merge request (note 33301)')
    }) as never)
    renderControl()

    const dialog = await openDialog(/publish 1 to !12/i)
    fireEvent.click(within(dialog).getByRole('button', { name: /publish to !12/i }))

    expect(await screen.findByText(/Every finding of this review is already on !12/i)).toBeTruthy()
  })
})

describe('the empties do not read alike', () => {
  it('a forge that refused does not read as a branch with no merge request', async () => {
    mockedGet.mockRejectedValue(new Error('401 token expired'))
    renderControl()

    const refused = await screen.findByText(/could not be asked/i)
    expect(refused.textContent).toContain('401 token expired')
    expect(screen.queryByText(/No open merge request has/i)).toBeNull()
  })

  it('a branch with no merge request says so, and it is not a failure', async () => {
    mockedGet.mockResolvedValue({ data: { merge_requests: [] } } as never)
    renderControl()

    expect(await screen.findByText(/No open merge request has/i)).toBeTruthy()
    expect(screen.queryByText(/could not be asked/i)).toBeNull()
  })

  it('a merge request on another branch is not this branch’s', async () => {
    mockedGet.mockResolvedValue({
      data: {
        merge_requests: [
          {
            provider_mr_id: '99',
            number: 13,
            title: 'Something else',
            source_branch: 'feat/other',
            target_branch: 'main',
            web_url: 'https://forge/mr/13',
            head_sha: 'aaaa',
          },
        ],
      },
    } as never)
    renderControl()

    // The discriminating input: the forge DID answer, with a merge request that
    // is not ours. Matching on "any open MR" would offer to publish this branch's
    // findings onto somebody else's change.
    expect(await screen.findByText(/No open merge request has/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
    expect(screen.queryByRole('link', { name: /open !13/i })).toBeNull()
  })

  it('a repository with no forge is not asked at all', async () => {
    renderControl({ provider: 'local', providerRepoId: '' })

    expect(screen.getByText(/no forge/i)).toBeTruthy()
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('a review that raised nothing publishes nothing and offers the merge request', async () => {
    forgeHasOurMergeRequest()
    renderControl({ findings: [] })

    expect(await screen.findByRole('link', { name: /open !12/i })).toBeTruthy()
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
  })

  it('a member without the grant is told which one, not given a button that answers 403', async () => {
    forgeHasOurMergeRequest()
    renderControl({ mayPublish: false })

    expect(await screen.findByText(/Publish to the merge request/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /publish/i })).toBeNull()
  })
})

describe('the comment says what it cannot carry', () => {
  it('a finding with no place says so, and its cause once — the review’s words, not the page’s', async () => {
    // Until ADR-171 the note called every such finding "place lost — the file no longer
    // differs from the base": a cause none of them had, composed by this page.
    forgeHasOurMergeRequest()
    renderControl({
      findings: [{ ...OTHER_FINDING, places: [], not_on_a_line_because: REMOVED_SIDE }],
    })

    const dialog = await openDialog(/publish 1 to !12/i)
    const preview = within(dialog).getByTestId('publish-preview').textContent ?? ''
    expect(preview).toContain('_no place_')
    expect(preview.split(REMOVED_SIDE).length - 1).toBe(1)
    expect(preview).not.toMatch(/no longer differs? from the base|change as a whole/)
  })

  it('an ungraded finding is not published as `info`', async () => {
    forgeHasOurMergeRequest()
    renderControl({ findings: [{ ...IN_NOTE, severity: '' }] })

    const dialog = await openDialog(/publish 1 to !12/i)
    const preview = within(dialog).getByTestId('publish-preview').textContent ?? ''
    // `info` is the LOWEST grade a model can assign; printing it for a finding
    // nobody graded would bury it among the trivial ones.
    expect(preview).toContain('ungraded')
    expect(preview).not.toContain('`info`')
  })
})
