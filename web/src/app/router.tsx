
import { createBrowserRouter } from 'react-router'

import MainLayout from '../layouts/MainLayout'
import HomePage from '../pages/HomePage'
import AtlasPage from '../pages/AtlasPage'
import ViewerPage from '../pages/ViewerPage'
import DownloadsPage from '../pages/DownloadsPage'
import AboutPage from '../pages/AboutPage'
import NotFoundPage from '../pages/NotFoundPage'

export const router = createBrowserRouter([
  {
    path: '/',
    element: <MainLayout />,
    children: [
      { index: true, element: <HomePage /> },
      { path: 'atlas', element: <AtlasPage /> },
      { path: 'viewer/:sceneId', element: <ViewerPage /> },
      { path: 'downloads', element: <DownloadsPage /> },
      { path: 'about', element: <AboutPage /> },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])
