# apps/web: web app and widget (React 19, TypeScript, Vite)

Two entry points from one code base: `index.html` (app) and `widget.html` (embeddable widget, `src/widget`).

- Commands: `npm run build --workspace apps/web` (type-check plus build), `npm run dev --workspace apps/web`.
- The widget must stay small and must not import app-only screens.
- Chat answers arrive as Server-Sent Events; render tokens as they come and resolve citation markers `[n]` to source cards.
- The browser never holds provider keys and never sends a tenant or prompt; the server resolves both from the token.
- Accessibility and right-to-left support are deferred but cheap to keep: use semantic elements and logical CSS properties.
