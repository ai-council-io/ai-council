/**
 * diagram-validator — HTTP entry point.
 *
 * POST /validate  {content, format} -> 200 {valid, content, fixes[], error, looksLikeDiagram}
 *
 * A rejected diagram is a SUCCESSFUL call: it answers with 200 and valid:false.
 * This is load-bearing. The caller wraps us in the shared circuit breaker
 * (packages/shared/src/ai_council_shared/resilience.py), which counts every
 * exception without a type filter — were a rejection an HTTP error, five bad
 * diagrams in a row would trip the breaker, the caller would conclude the
 * validator is down, and it would start storing bodies unvalidated. 5xx is
 * reserved for genuine faults.
 */

import { createServer } from 'node:http'
import { getParser } from './mermaid.mjs'
import { validateEntry } from './lint.mjs'

const PORT = Number(process.env.AI_COUNCIL_DIAGRAM_VALIDATOR_PORT ?? 8080)
const MAX_BODY_BYTES = 2 * 1024 * 1024

function send(res, status, payload) {
  const body = JSON.stringify(payload)
  res.writeHead(status, {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(body),
  })
  res.end(body)
}

async function readJson(req) {
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > MAX_BODY_BYTES) throw new Error('Request body too large')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}

const server = createServer(async (req, res) => {
  const url = req.url ?? '/'

  if (req.method === 'GET' && url.startsWith('/health/')) {
    send(res, 200, { status: 'ok' })
    return
  }

  if (req.method !== 'POST' || url !== '/validate') {
    send(res, 404, { error: 'not_found' })
    return
  }

  let body
  try {
    body = await readJson(req)
  } catch (err) {
    send(res, 400, { error: 'bad_request', message: String(err.message ?? err) })
    return
  }

  const content = typeof body?.content === 'string' ? body.content : null
  const format = typeof body?.format === 'string' ? body.format : 'markdown'
  if (content === null) {
    send(res, 400, { error: 'bad_request', message: "field 'content' must be a string" })
    return
  }

  try {
    const parse = await getParser()
    const result = await validateEntry({ content, format }, parse)
    send(res, 200, result)
  } catch (err) {
    // A fault in the validator itself — the caller must be able to tell this
    // apart from "the diagram is bad", so it goes out as a 5xx.
    console.error('validation failed', err)
    send(res, 500, { error: 'validator_error', message: String(err?.message ?? err) })
  }
})

server.listen(PORT, () => {
  console.log(`diagram-validator listening on :${PORT}`)
})
