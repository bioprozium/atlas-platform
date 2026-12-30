
import { NavLink, Outlet } from 'react-router'

export default function MainLayout() {
  return (
    <>
      <header>
        <nav aria-label="Main navigation">
          <NavLink to="/" end>Home</NavLink>
          <NavLink to="/atlas">Atlas</NavLink>
          <NavLink to="/downloads">Downloads</NavLink>
          <NavLink to="/about">About</NavLink>
        </nav>
      </header>

      <main>
        <Outlet />
      </main>

      <footer>
        Open 3D Atlas — Bioprozium
      </footer>
    </>
  )
}
