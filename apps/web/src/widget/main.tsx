import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

function Widget() {
  return <p style={{ fontFamily: 'system-ui, sans-serif' }}>Eurus widget skeleton.</p>;
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Widget />
  </StrictMode>,
);
