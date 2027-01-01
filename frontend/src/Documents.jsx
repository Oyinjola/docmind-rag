import { useState } from 'react'

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`

export default function Documents({ documents, loaded, onUpload, onDelete, onOpen }) {
  const [uploading, setUploading] = useState(null) // name of the file being uploaded
  const [message, setMessage] = useState(null) // { text, isError }
  const [dragging, setDragging] = useState(false)

  async function upload(file) {
    if (!file || uploading) return
    setUploading(file.name)
    setMessage(null)
    try {
      const { document, created } = await onUpload(file)
      setMessage({
        text: created ? `${document.filename} is ready.` : `You already have this file: ${document.filename}.`,
      })
    } catch (error) {
      setMessage({ text: error.message, isError: true })
    } finally {
      setUploading(null)
    }
  }

  async function remove(document) {
    if (!window.confirm(`Delete ${document.filename}? Its citations will be deleted too.`)) return
    setMessage(null)
    try {
      await onDelete(document)
    } catch (error) {
      setMessage({ text: error.message, isError: true })
    }
  }

  return (
    <aside className="documents">
      <h2>Documents</h2>
      <label
        className={dragging ? 'upload dragging' : 'upload'}
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          upload(e.dataTransfer.files[0])
        }}
      >
        <input
          type="file"
          accept="application/pdf,.pdf"
          disabled={uploading !== null}
          onChange={(e) => {
            upload(e.target.files[0])
            e.target.value = '' // so the same file can be chosen again
          }}
        />
        {uploading ? (
          `Reading ${uploading}…`
        ) : (
          <>
            <strong>Upload a PDF</strong> or drop one here
            <small>Up to 20 MB and 300 pages</small>
          </>
        )}
      </label>
      <p className={message?.isError ? 'message error' : 'message'} role="status">
        {message?.text}
      </p>
      <ul>
        {documents.map((d) => (
          <li key={d.id}>
            <button className="open" onClick={() => onOpen(d)}>
              {d.filename}
              <small>
                {plural(d.page_count, 'page')}
                {d.pages_without_text > 0 && `, ${d.pages_without_text} with no readable text`}
              </small>
            </button>
            <button className="delete" aria-label={`Delete ${d.filename}`} onClick={() => remove(d)}>
              ×
            </button>
          </li>
        ))}
      </ul>
      {loaded && documents.length === 0 && <p className="hint">Nothing uploaded yet.</p>}
    </aside>
  )
}
