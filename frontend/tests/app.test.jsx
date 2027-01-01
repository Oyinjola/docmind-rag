// Tests for the page. The server and the PDF reader are stand-ins.
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, test, vi } from 'vitest'
import App from '../src/App.jsx'

const drawnPages = vi.hoisted(() => [])
vi.mock('../src/pdf.js', () => ({
  openPdf: () => ({
    promise: Promise.resolve({
      numPages: 3,
      getPage: async (number) => ({
        getViewport: () => ({ width: 612, height: 792 }),
        render: () => {
          drawnPages.push(number)
          return { promise: Promise.resolve(), cancel() {} }
        },
      }),
    }),
    destroy() {},
  }),
}))

const DOC = { id: 'd1', filename: 'biology.pdf', page_count: 3, pages_without_text: 0 }
const CITATION = {
  marker: 1,
  document_id: 'd1',
  filename: 'biology.pdf',
  page_number: 2,
  page_width: 600,
  page_height: 800,
  text: 'Cells make energy.',
  rects: [
    [60, 80, 300, 96],
    [60, 100, 120, 116],
  ],
}
const ANSWERED = {
  id: 'q1',
  question: 'What do cells do?',
  answer: 'They make energy. [1]',
  found: true,
  citations: [CITATION],
}

let server // "METHOD /path" → [status, body], or 'down'

beforeEach(() => {
  drawnPages.length = 0
  server = {
    'GET /api/documents': [200, { documents: [DOC] }],
    'GET /api/questions': [200, { questions: [] }],
  }
  vi.stubGlobal('fetch', vi.fn(async (path, { method = 'GET' } = {}) => {
    const reply = server === 'down' ? 'down' : server[`${method} ${path}`]
    if (reply === 'down') throw new TypeError('Failed to fetch')
    const [status, body] = reply
    return new Response(status === 204 ? null : typeof body === 'string' ? body : JSON.stringify(body), { status })
  }))
  HTMLCanvasElement.prototype.getContext = () => ({ drawImage() {} })
})

const pdf = () => new File(['%PDF-'], 'notes.pdf', { type: 'application/pdf' })
const chooseFile = () => userEvent.upload(screen.getByLabelText(/upload a pdf/i), pdf())
const highlights = () => document.querySelectorAll('mark')

async function ask(question) {
  await screen.findByText('biology.pdf')
  await userEvent.type(screen.getByLabelText('Your question'), `${question}{Enter}`)
}

test('clicking a citation opens its page with the passage highlighted', async () => {
  server['POST /api/questions'] = [201, ANSWERED]
  render(<App />)
  await ask('What do cells do?')
  await userEvent.click(await screen.findByRole('button', { name: 'Source 1: biology.pdf, page 2' }))

  expect(await screen.findByText('Page 2 of 3')).toBeTruthy()
  await waitFor(() => expect(highlights()).toHaveLength(2))
  expect(drawnPages).toEqual([2])
  const { left, top, width, height } = highlights()[0].style
  expect([left, top, width, height]).toEqual(['10%', '10%', '40%', '2%'])
})

test('the highlight only shows on its own page', async () => {
  server['GET /api/questions'] = [200, { questions: [ANSWERED] }]
  render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: /source 1/i }))
  await waitFor(() => expect(highlights()).toHaveLength(2))
  await userEvent.click(screen.getByRole('button', { name: 'Next page' }))
  await waitFor(() => expect(drawnPages).toEqual([2, 3]))
  expect(highlights()).toHaveLength(0)
  await userEvent.click(screen.getByRole('button', { name: 'Previous page' }))
  await waitFor(() => expect(highlights()).toHaveLength(2))
})

test('saved documents and questions come back after a refresh', async () => {
  server['GET /api/questions'] = [200, { questions: [ANSWERED] }]
  render(<App />)
  expect(await screen.findByText('biology.pdf')).toBeTruthy()
  expect(screen.getByText('What do cells do?')).toBeTruthy()
})

test('a document is listed only after the server confirms it', async () => {
  server['GET /api/documents'] = [200, { documents: [] }]
  server['POST /api/documents'] = [201, { created: true, document: { ...DOC, id: 'd2', filename: 'notes.pdf' } }]
  render(<App />)
  await screen.findByText('Nothing uploaded yet.')
  await chooseFile()
  expect(await screen.findByText('notes.pdf is ready.')).toBeTruthy()
  expect(within(screen.getByRole('list')).getByText('notes.pdf')).toBeTruthy()
})

// The old page said "Indexed" here.
test.each([
  ['the server is down', 'down', /can't reach the docmind server/i],
  ['a proxy answers instead', [500, ''], /can't reach the docmind server/i],
  ['the database is down', [503, { error: "The database isn't available. Nothing was saved." }], /database isn't available/i],
  ['the file is refused', [422, { error: "This file isn't a PDF." }], /isn't a pdf/i],
])('an upload never claims success when %s', async (_, reply, message) => {
  server['POST /api/documents'] = reply
  render(<App />)
  await screen.findByText('biology.pdf')
  await chooseFile()
  expect(await screen.findByText(message)).toBeTruthy()
  expect(screen.queryByText(/ready|notes\.pdf/)).toBeNull()
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
})

test('uploading a file you already have says so and lists it once', async () => {
  server['POST /api/documents'] = [200, { created: false, document: DOC }]
  render(<App />)
  await screen.findByText('biology.pdf')
  await chooseFile()
  expect(await screen.findByText('You already have this file: biology.pdf.')).toBeTruthy()
  expect(screen.getAllByRole('listitem')).toHaveLength(1)
})

test('a server that is down at the start is reported, and can be retried', async () => {
  const working = server
  server = 'down'
  render(<App />)
  expect((await screen.findByRole('alert')).textContent).toMatch(/can't reach/i)
  expect(screen.queryByText('Nothing uploaded yet.')).toBeNull()
  server = working
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('biology.pdf')).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()
})

test('a failed question shows the error and keeps what you typed', async () => {
  server['POST /api/questions'] = [502, { error: 'The OpenAI account is out of credit.' }]
  render(<App />)
  await ask('Why?')
  expect((await screen.findByRole('alert')).textContent).toBe('The OpenAI account is out of credit.')
  expect(screen.getByLabelText('Your question').value).toBe('Why?')
})

test('deleting a document disables its citations and closes it', async () => {
  server['GET /api/questions'] = [200, { questions: [ANSWERED] }]
  server['DELETE /api/documents/d1'] = [204]
  vi.stubGlobal('confirm', () => true)
  render(<App />)
  await userEvent.click(await screen.findByRole('button', { name: /source 1/i }))
  await userEvent.click(screen.getByRole('button', { name: 'Delete biology.pdf' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: /source 1/i })).toBeNull())
  expect(screen.getByTitle('This document was deleted').textContent).toBe('1')
  expect(screen.queryByText(/^Page/)).toBeNull()
})

test('document names and answers are shown as plain text, never as HTML', async () => {
  const nasty = '<img src=x onerror=alert(1)>'
  server['GET /api/documents'] = [200, { documents: [{ ...DOC, filename: nasty }] }]
  server['GET /api/questions'] = [200, { questions: [{ ...ANSWERED, answer: nasty, citations: [] }] }]
  render(<App />)
  expect(await screen.findAllByText(nasty)).toHaveLength(2)
  expect(document.querySelector('img')).toBeNull()
})

const LOCKED = [401, { error: 'Enter the passcode to use DocMind.' }]

test('the passcode is asked for first, and a wrong one is refused', async () => {
  const unlocked = server
  server = { 'GET /api/documents': LOCKED, 'GET /api/questions': LOCKED }
  server['POST /api/login'] = [403, { error: "That passcode isn't right." }]
  render(<App />)
  const box = await screen.findByLabelText('Passcode')
  expect(screen.queryByLabelText('Your question')).toBeNull()
  await userEvent.type(box, 'wrong{Enter}')
  expect((await screen.findByRole('alert')).textContent).toBe("That passcode isn't right.")

  server = { ...unlocked, 'POST /api/login': [204] }
  await userEvent.clear(box)
  await userEvent.type(box, 'right one{Enter}')
  expect(await screen.findByText('biology.pdf')).toBeTruthy()
  const [, sent] = fetch.mock.calls.findLast(([path]) => path === '/api/login')
  expect(JSON.parse(sent.body)).toEqual({ passcode: 'right one' })
})

test('if the passcode changes while you are using the page, it asks again', async () => {
  server['POST /api/questions'] = LOCKED
  render(<App />)
  await ask('Why?')
  expect(await screen.findByLabelText('Passcode')).toBeTruthy()
})
