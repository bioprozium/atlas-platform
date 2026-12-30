# Open 3D Atlas — Web Client

React and TypeScript client for Open 3D Atlas.

## Architecture

The web client communicates with the backend exclusively through the REST API. It must not access PostgreSQL directly or depend on backend internals.

The client follows an offline-first architecture. Downloaded 3D models, scientific annotations, and versioned manifests must be stored locally in the browser and remain accessible without an internet connection.

## Technology Stack

- React
- TypeScript
- Vite
- ESLint
- npm

## Local Development

Install dependencies:

```bash
npm ci
```

Start the development server:

```bash
npm run dev
```

Create a production build:

```bash
npm run build
```

Run lint checks:

```bash
npm run lint
```

Preview the production build:

```bash
npm run preview
```

## Development Status

The web client is currently in the foundation stage. Scientific 3D rendering, REST API integration, and offline storage are planned but not yet implemented.

## Project Guidelines

- [Repository guidance](../AGENTS.md)
- [Project documentation](../docs/)
- [API contracts](../contracts/)
- [Asset licensing policy](../docs/ASSET-LICENSING.md)
- [MIT License](../LICENSE)