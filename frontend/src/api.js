// Every call to the server goes through request(), which throws an Error with a
// message fit to show the user. Nothing here ever pretends a failed call worked.

/** Thrown when the passcode hasn't been entered, or has changed. */
export class LoginNeeded extends Error {}

const UNREACHABLE = "Can't reach the DocMind server. Nothing was saved."

async function request(path, options) {
  let response
  try {
    response = await fetch(path, options)
  } catch {
    throw new Error(UNREACHABLE)
  }
  if (response.status === 204) return null
  let body
  try {
    body = await response.json()
  } catch {
    throw new Error(UNREACHABLE) // not from our server, which always sends JSON
  }
  if (response.status === 401) throw new LoginNeeded(body.error)
  if (!response.ok) throw new Error(body.error || 'Something went wrong. Please try again.')
  return body
}

const postJson = (path, body) =>
  request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })

export const logIn = (passcode) => postJson('/api/login', { passcode })

export const fileUrl = (documentId) => `/api/documents/${documentId}/file`

export const listDocuments = async () => (await request('/api/documents')).documents
export const listQuestions = async () => (await request('/api/questions')).questions

export function uploadDocument(file) {
  const form = new FormData()
  form.append('file', file)
  return request('/api/documents', { method: 'POST', body: form })
}

export const deleteDocument = (id) => request(`/api/documents/${id}`, { method: 'DELETE' })

export const askQuestion = (question) => postJson('/api/questions', { question })
