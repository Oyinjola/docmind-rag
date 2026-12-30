import { useEffect, useRef, useState } from 'react'

export default function Chat({ questions, loading, canAsk, activeCitation, onAsk, onCite }) {
  const [draft, setDraft] = useState('')
  const [asking, setAsking] = useState(null) // the question being answered
  const [error, setError] = useState(null)
  const end = useRef(null)

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [questions.length, asking, error])

  async function submit(event) {
    event?.preventDefault()
    const question = draft.trim()
    if (!question || asking || !canAsk) return
    setAsking(question)
    setDraft('')
    setError(null)
    try {
      await onAsk(question)
    } catch (e) {
      setError(e.message)
      setDraft(question) // so it isn't lost
    } finally {
      setAsking(null)
    }
  }

  return (
    <section className="chat">
      <div className="messages">
        {questions.length === 0 && !asking && (
          <div className="welcome">
            {loading ? (
              'Loading…'
            ) : (
              <>
                <h2>Ask your documents anything</h2>
                <p>
                  Every answer links to the exact passage it came from. Click a number like{' '}
                  <span className="cite">1</span> to see it in the PDF.
                </p>
              </>
            )}
          </div>
        )}
        {questions.map((q) => (
          <article key={q.id}>
            <p className="question">{q.question}</p>
            <Answer {...q} activeCitation={activeCitation} onCite={onCite} />
          </article>
        ))}
        {asking && (
          <article>
            <p className="question">{asking}</p>
            <p className="answer thinking" role="status">
              Searching your documents…
            </p>
          </article>
        )}
        {error && (
          <p className="message error" role="alert">
            {error}
          </p>
        )}
        <div ref={end} />
      </div>
      <form onSubmit={submit}>
        <textarea
          aria-label="Your question"
          rows={2}
          maxLength={500}
          value={draft}
          placeholder={canAsk ? 'Ask a question about your documents' : 'Upload a PDF to start asking'}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) submit(e)
          }}
        />
        <button disabled={!canAsk || !draft.trim() || asking !== null}>Ask</button>
      </form>
    </section>
  )
}

/** The answer's text, with each [1] turned into a button for its citation. */
function Answer({ answer, found, citations, activeCitation, onCite }) {
  const pieces = answer.split(/\[(\d+)\]/) // text, number, text, number, ...
  return (
    <p className={found ? 'answer' : 'answer not-found'}>
      {pieces.map((piece, i) => {
        if (i % 2 === 0) return piece
        const citation = citations.find((c) => c.marker === Number(piece))
        if (!citation) {
          return (
            <span key={i} className="cite deleted" title="This document was deleted">
              {piece}
            </span>
          )
        }
        return (
          <button
            key={i}
            className={citation === activeCitation ? 'cite active' : 'cite'}
            aria-label={`Source ${piece}: ${citation.filename}, page ${citation.page_number}`}
            title={`${citation.filename}, page ${citation.page_number}`}
            onClick={() => onCite(citation)}
          >
            {piece}
          </button>
        )
      })}
    </p>
  )
}
