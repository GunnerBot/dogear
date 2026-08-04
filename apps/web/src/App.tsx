/** Route table for the dogear shell. */
import {createBrowserRouter, RouterProvider} from 'react-router-dom';
import {ToastProvider} from './components/Toast';
import {AppShell} from './layout/AppShell';
import {ChatView} from './routes/ChatView';
import {LibraryView} from './routes/LibraryView';

const router = createBrowserRouter([
  {
    path: '/',
    element: <AppShell />,
    children: [
      {index: true, element: <ChatView />},
      {path: 'documents', element: <LibraryView />},
    ],
  },
]);

export function App() {
  return (
    <ToastProvider>
      <RouterProvider router={router} />
    </ToastProvider>
  );
}
