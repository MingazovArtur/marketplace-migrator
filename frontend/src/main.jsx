import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import './index.css';
import App from './App.jsx';

/* Round 7: провидеры данных и маршрутов.
 *
 * Round 38 (SEO-инфра): BrowserRouter вместо HashRouter. В проде SPA живёт
 * под /app (basename '/app', catch-all внутри /app — nginx), корень сайта —
 * индексируемый статический маркетинг (dist-seo), в dev — basename '/',
 * сервер на :5173 работает как раньше. Легаси-хэш-ссылки прошлого формата
 * редиректятся инлайн-скриптом в index.html (карта — frontend/tools/seo/redirect-map.json).
 *
 * QueryClient: единый кэш на всё приложение. refetchOnWindowFocus выключен —
 * обновления управляются инвалидацией после мутаций, а не фокусом окна. */
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
      staleTime: 15_000,
    },
  },
});

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter basename={import.meta.env.PROD ? '/app' : '/'}>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>
);
