import { useEffect, useState } from 'react'
import * as api from './api.js'
import Chat from './Chat.jsx'
import Documents from './Documents.jsx'
import PdfViewer from './PdfViewer.jsx'

export default function App() {
  const [documents, setDocuments] = useState([])
  const [questions, setQuestions] = useState([])
  const [status, setStatus] = useState('loading') // loading, ready or an error message
  // What the PDF panel shows: { documentId, filename, page, citation }
  const [viewing, setViewing] = useState(null)

  async function load() {
    setStatus('loading')
    try {
      const [docs, asked] = await Promise.all([api.listDocuments(), api.listQuestions()])
      setDocuments(docs)
      setQuestions(asked)
      setStatus('ready')
    } catch (error) {
      setStatus(error.message)
    }
  }

  useEffect(() => {
    load()
  }, [])

  async function upload(file) {
    const { document, created } = await api.uploadDocument(file)
    // Shown only now, after the server has confirmed it's saved.
    if (created) setDocuments((docs) => [document, ...docs])
    return { document, created }
  }

  async function remove(document) {
    await api.deleteDocument(document.id)
    setDocuments((docs) => docs.filter((d) => d.id !== document.id))
    setViewing((v) => (v?.documentId === document.id ? null : v))
    // Its citations went with it.
    setQuestions((asked) =>
      asked.map((q) => ({
        ...q,
        citations: q.citations.filter((c) => c.document_id !== document.id),
      })),
    )
  }

  async function ask(question) {
    const answered = await api.askQuestion(question)
    setQuestions((asked) => [...asked, answered])
  }

  return (
    <div className={viewing ? 'app viewing' : 'app'}>
      <header>
        <h1>
          Doc<span>Mind</span>
        </h1>
      </header>
      {status !== 'loading' && status !== 'ready' && (
        <div className="banner" role="alert">
          {status}
          <button onClick={load}>Try again</button>
        </div>
      )}
      <main>
        <Documents
          documents={documents}
          loaded={status === 'ready'}
          onUpload={upload}
          onDelete={remove}
          onOpen={(d) => setViewing({ documentId: d.id, filename: d.filename, page: 1 })}
        />
        <Chat
          questions={questions}
          loading={status === 'loading'}
          canAsk={status === 'ready' && documents.length > 0}
          activeCitation={viewing?.citation}
          onAsk={ask}
          onCite={(c) =>
            setViewing({
              documentId: c.document_id,
              filename: c.filename,
              page: c.page_number,
              citation: c,
            })
          }
        />
        {viewing && (
          <PdfViewer
            key={viewing.documentId}
            {...viewing}
            onPage={(page) => setViewing((v) => ({ ...v, page }))}
            onClose={() => setViewing(null)}
          />
        )}
      </main>
    </div>
  )
}
