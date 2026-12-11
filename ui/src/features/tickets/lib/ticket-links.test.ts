import { describe, expect, it } from 'vitest'
import { ticketProvider } from '../api/ticket-providers'
import { exampleProjectLink } from './ticket-links'

const redmine = ticketProvider('redmine')!
const github = ticketProvider('github')!
const jira = ticketProvider('jira')!

describe('exampleProjectLink', () => {
  it('shows a Redmine project link on the person’s own server', () => {
    expect(exampleProjectLink(redmine, 'https://redmine.example.net/')).toBe('https://redmine.example.net/projects/my-project')
  })

  it('shows a repository link on the host people see, not the API host', () => {
    expect(exampleProjectLink(github, 'https://api.github.com')).toBe('https://github.com/owner/repository')
    expect(exampleProjectLink(github, 'https://ghe.corp.example/api/v3')).toBe(
      'https://ghe.corp.example/owner/repository',
    )
  })

  it('shows a Jira project link on the person’s own site, with its context path', () => {
    expect(exampleProjectLink(jira, 'https://acme.atlassian.net/')).toBe('https://acme.atlassian.net/browse/PROJ')
    expect(exampleProjectLink(jira, 'https://jira.corp.example/jira')).toBe(
      'https://jira.corp.example/jira/browse/PROJ',
    )
  })

  it('falls back to the generic example without a known address', () => {
    expect(exampleProjectLink(redmine, undefined)).toBe(redmine.linkPlaceholder)
  })
})
