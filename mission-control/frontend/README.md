# Mac Local AI OS: user interface

React 19, Vite, Tailwind 4, ECharts, and three.js for Bot City.

```sh
npm ci
npm run dev      # http://127.0.0.1:5173 with live reload (the backend must run on :8090)
npm run build    # type check and build into dist/, which the backend serves
npm run lint
```

Pages are in `src/pages`, shared parts in `src/components`, the menu in
`src/config/navigation.ts`.
