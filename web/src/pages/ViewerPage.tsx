
import { useParams } from 'react-router'

export default function ViewerPage() {
  const { sceneId } = useParams()

  return (
    <section>
      <h1>3D Viewer</h1>
      <p>Scene ID: {sceneId}</p>
    </section>
  )
}
