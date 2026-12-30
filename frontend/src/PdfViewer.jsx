import { useEffect, useRef, useState } from 'react'
import { fileUrl } from './api.js'
import { openPdf } from './pdf.js'

export default function PdfViewer({ documentId, filename, page, citation, onPage, onClose }) {
  const [pdf, setPdf] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    const task = openPdf(fileUrl(documentId))
    let closed = false
    task.promise.then(
      (loaded) => !closed && setPdf(loaded),
      () => !closed && setError("This PDF couldn't be opened. Check the server is running."),
    )
    return () => {
      closed = true
      task.destroy()
    }
  }, [documentId])

  return (
    <section className="viewer" aria-label={`Viewing ${filename}`}>
      <div className="viewer-bar">
        <strong title={filename}>{filename}</strong>
        <button aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          ‹
        </button>
        <span>
          Page {page}
          {pdf && ` of ${pdf.numPages}`}
        </span>
        <button
          aria-label="Next page"
          disabled={!pdf || page >= pdf.numPages}
          onClick={() => onPage(page + 1)}
        >
          ›
        </button>
        <button aria-label="Close PDF" onClick={onClose}>
          ×
        </button>
      </div>
      <div className="viewer-page">
        {error && (
          <p className="message error" role="alert">
            {error}
          </p>
        )}
        {!pdf && !error && <p className="hint">Opening…</p>}
        {pdf && (
          <Page
            pdf={pdf}
            number={page}
            citation={citation?.page_number === page ? citation : null}
            onError={() => setError("This page couldn't be shown.")}
          />
        )}
      </div>
    </section>
  )
}

function Page({ pdf, number, citation, onError }) {
  const canvas = useRef(null)
  const firstHighlight = useRef(null)
  const [drawn, setDrawn] = useState(null) // number of the page on screen

  useEffect(() => {
    let task
    let cancelled = false
    async function draw() {
      const page = await pdf.getPage(number)
      if (cancelled) return
      // Drawn at 2x so it stays sharp. CSS then fits it to the panel.
      const viewport = page.getViewport({ scale: 2 })
      // Drawn off screen first, so a half-drawn or old page is never shown.
      const buffer = document.createElement('canvas')
      buffer.width = Math.floor(viewport.width)
      buffer.height = Math.floor(viewport.height)
      task = page.render({ canvas: buffer, viewport })
      await task.promise
      if (cancelled) return
      canvas.current.width = buffer.width
      canvas.current.height = buffer.height
      canvas.current.getContext('2d').drawImage(buffer, 0, 0)
      setDrawn(number)
    }
    draw().catch(() => !cancelled && onError())
    return () => {
      cancelled = true
      task?.cancel()
    }
  }, [pdf, number])

  const ready = drawn === number
  useEffect(() => {
    if (ready) firstHighlight.current?.scrollIntoView?.({ block: 'center' })
  }, [ready, citation])

  // Positions are stored in the page's own units, so percentages fit any size.
  const percent = (value, total) => `${(100 * value) / total}%`
  return (
    <div className="page">
      <canvas ref={canvas} role="img" aria-label={`Page ${number}`} />
      {ready &&
        citation?.rects.map(([x0, y0, x1, y1], i) => (
          <mark
            key={i}
            ref={i === 0 ? firstHighlight : null}
            style={{
              left: percent(x0, citation.page_width),
              top: percent(y0, citation.page_height),
              width: percent(x1 - x0, citation.page_width),
              height: percent(y1 - y0, citation.page_height),
            }}
          />
        ))}
    </div>
  )
}
