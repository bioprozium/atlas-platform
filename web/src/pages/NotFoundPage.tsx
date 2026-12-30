
import { Link } from 'react-router'

export default function NotFoundPage() {
  return (
    <section>
      <h1>404 — Page not found</h1>
      <Link to="/">Return to home</Link>
    </section>
  )
}
