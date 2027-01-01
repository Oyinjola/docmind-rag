import { useState } from 'react'
import { logIn } from './api.js'

export default function Login({ onLogin }) {
  const [passcode, setPasscode] = useState('')
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState(null)

  async function submit(event) {
    event.preventDefault()
    setChecking(true)
    setError(null)
    try {
      await logIn(passcode)
      onLogin()
    } catch (e) {
      setError(e.message)
      setChecking(false)
    }
  }

  return (
    <form className="login" onSubmit={submit}>
      <h1>
        Doc<span>Mind</span>
      </h1>
      <label>
        Passcode
        <input
          type="password"
          autoComplete="current-password"
          autoFocus
          value={passcode}
          onChange={(e) => setPasscode(e.target.value)}
        />
      </label>
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
      <button disabled={!passcode || checking}>{checking ? 'Checking…' : 'Enter'}</button>
    </form>
  )
}
