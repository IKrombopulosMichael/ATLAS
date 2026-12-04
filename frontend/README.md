# ATLAS Frontend — Control Room

React 19 + TypeScript (strict) + Vite 7 + Tailwind v4. Implements
`docs/API_CONTRACT.md` exactly. No stock component library — the design
system lives in `src/styles/theme.css` (`@theme` tokens + CSS variables, so a
light theme can layer later).

## Run

```bash
cd frontend
npm install
npm run dev      # http://localhost:5173 — proxies /api and /ws → http://127.0.0.1:8000
npm run build    # tsc --noEmit && vite build
```

The backend must be running for live data. With it down, every panel shows an
honest error state plus an opt-in **DEV MOCK** button — scripted demo data,
always labeled with a persistent ribbon. Demo data is never shipped as real
functionality and demo mode disables itself the moment the backend answers.

## Layout

```
src/
  App.tsx                  hash routes + provider stack
  main.tsx                 React 19 root
  styles/theme.css         design tokens (@theme), base, animations
  lib/
    api.ts                 typed REST client (every contract route) + ChatSocket (reconnect w/ backoff, frame unions)
    types.ts               TS mirror of contracts.py + the ServerFrame/ClientFrame unions
    format.ts              mono-formatters (latency, tokens, contexts, JSON, time)
    mock.ts                DEV MOCK data + scripted stream frames (never live output)
    useResource.ts         loading / error / demo-opt-in loader for panels
  state/
    AppProvider.tsx        backend health probe (30s), demo-mode switch
    ChatProvider.tsx       conversations, history, WS streaming, approvals, inspector feed
    ToastProvider.tsx      toasts
  components/              Logo (wordmark), StatusDot, icons (inline SVG), ui primitives, DemoRibbon
  shell/                   LeftRail · ConversationSidebar · RightInspector · AppShell
  chat/                    ChatView · MessageRow · ToolCallCard · Composer
  panels/                  Models · Agents · Memory · Tools · Settings
```

## Design system rules

- Near-black slate surfaces; hairline 1px borders (`--color-hairline`, white/8);
  subtle elevation on cards.
- ONE signature accent: teal `#2DD4BF` (`text/bg/border-accent*`) — status and
  primary actions only. Amber = warnings, red = failures, green = healthy.
- Inter for UI, JetBrains Mono (`.font-technical`) for ids, latencies, JSON.
- Status dot is the only status primitive; tone comes from `toneForStatus`.
- Providers are displayed by NAME only — never key values (only the key's env
  var NAME is shown, per the data model).

## Contract decisions worth knowing

- Message history uses `GET /api/conversations/{id}/messages` (explicit route);
  `GET /api/conversations/{id}` is metadata only — avoids guessing whether the
  detail endpoint embeds messages.
- If the chat WebSocket never opens (2.8s), sends fall back to
  `POST /api/chat` (non-streaming) and the user gets a toast saying so.
- Unknown WS frames arrive as `{type:"unknown"}` and are ignored (forward-compat).
- Approvals resolve over the socket (`{type:"approve",…}`) when a stream is
  live, else via `POST /api/approvals/{id}/resolve`.
- Attachments are metadata placeholders (`{name,type,size}`) — the contract
  defines `attachments: []` but no upload endpoint; the composer says so.