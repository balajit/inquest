# Design: UI architecture — sibling web app for investigation and operator surfaces

Status: draft for UI team handover. Nothing here changes backend behavior. This document specifies the sibling web repo structure, contract with the edge API, and the screens the UI team builds first.

## Context

The backend serves a FastAPI app titled `Inquest Edge` from `src/inquest/edge/app.py` via `create_app(services: EdgeServices)`. Routes live in `src/inquest/edge/routes_gateway.py` and are thin: validate the body, call the port, return the envelope. No business logic lives in the routes. The server owns its checkout root; the client never ships a corpus.

Current routes:

- `GET /healthz` returns `{"ok": true}` with no I/O.
- `POST /v1/code/search` takes `CodeSearchBody` and returns `CodeSearchResult` over the server-configured checkout.
- `POST /v1/logs/search` takes `LogSearchRequest` and returns `LogSearchResult`; tenant scoping is enforced by the adapter.
- `POST /v1/catalog/capture` takes `CatalogCaptureBody` and returns `DatabaseCatalogResult`; read-only against the tenant database.
- `POST /v1/evidence/retrieve` takes `EvidenceRequest` and returns `EvidenceResult`; grants enforced per row.

Every request body carries `tenant_id`. All Pydantic bodies are frozen. OpenAPI is served from the app and covers every route. Dev serving uses `src/inquest/edge/serve.py:create_dev_app` as a zero-argument `uvicorn --factory` entry point against local backends only.

Domain values the UI must render verbatim, never rephrase into new vocabularies:

- `EvidenceSource` closed vocab: `code`, `table`, `catalog`, `log`, `row`.
- `MissedSource.reason` closed vocab: `empty`, `ungranted:<reason>`, `unconfigured`, `truncated`.
- `MembershipRole` closed vocab: `member`, `admin`.
- `tenant_id` is `{operator-prefix}-{entered}`, composed server-side from operator context plus the entered suffix, immutable after creation, confirmed in UI before creation, never edited.

Session rule the UI must enforce in its own navigation: one session shows exactly one tenant. Switching tenants is a new session context, never an in-place mutation of a loaded investigation. Standing derives from membership count and is never stored.

No `docs/dev/architecture.md` exists in the project; the architecture source of truth is `docs/architecture/` plus the design docs in this directory.

## References

- [FastAPI dependency injection](https://fastapi.tiangolo.com/tutorial/dependencies/) — Confirms services ride on app state via `EdgeServices`, so the UI treats the backend as stateless per request with `tenant_id` on every body.
- [OpenAPI TypeScript codegen](https://github.com/openapi-ts/openapi-typescript) — Informs the contract-first client strategy where the backend `/openapi.json` is the single source of generated types.
- [TanStack Query docs](https://tanstack.com/query/latest) — Informs server-state caching keyed by tenant plus request hash, with misses rendered as explicit absence rather than errors.
- [TanStack Table docs](https://tanstack.com/table/latest) — Informs the evidence-grid approach with virtualized rows and stable `ref` keys.
- [TanStack Virtual docs](https://tanstack.com/virtual/latest) — Informs windowing for large code and log result sets without paginating through the backend.
- [Shiki docs](https://shiki.style/) — Informs syntax highlighting for code excerpts without shipping a language server to the client.
- [Vite docs](https://vite.dev/guide/) — Informs the dev proxy and build setup for the sibling repo.
- [Operator management](operator-management.md) — Defines operator, tenant, membership, default tenant, session tenant, and `tenant_id` shape the UI onboarding flow must follow.
- [Repo guiding agent](repo-guiding-agent.md) — Defines `summary`, `responsibilities`, `workflows` curated shape and the top-k with reasons contract the UI renders, never a top-1 answer.
- [Orchestration agentic investigation draft](orchestration-agentic-investigation-draft.md) — Defines the investigation run shape, confidence bands, and HITL expectations the run-detail screen anticipates without implementing the loop.

## Goals / Non-Goals

**Goals:**

- Sibling repo scaffold with React, Vite, TypeScript strict, Tailwind, TanStack Query/Table/Virtual, Shiki.
- Contract-first API client generated from backend `/openapi.json` with frozen request/response types.
- BFF auth pattern supporting local signin plus Microsoft Entra OIDC out of box; UI never stores tokens in readable script state.
- Same-process static serving first: backend serves the built bundle, no separate deploy topology in this phase.
- Four initial surfaces: tenant picker, evidence retrieve, code search, run/investigation detail anticipating orchestration.
- Tenant-session discipline enforced in routing: one tenant per session context.
- Accessibility baseline meeting WCAG 2.1 AA for all four surfaces.

**Non-Goals:**

- Investigation loop controls, claim verification UI, or orchestration writes (backend C01/C02 surfaces are not yet exposed on edge).
- Intake/batch submission screens until intake routes land on edge (types are stubbed only).
- Token rotation automation, webhooks, PR ingestion displays.
- Separate CDN deploy, server-side rendering, or offline-first sync.
- Design system beyond Tailwind plus a small component set.

## Decisions

### D1: Sibling repo, never a subdirectory of the backend

**Decision:** The UI lives in a sibling repository next to `inquest`, for example `../inquest-ui`. It is a standalone Vite app. The backend repo holds only this design doc and the static-serving mount; no `package.json`, no `node_modules`, no built assets are ever committed to the backend repo.

```bash
# sibling layout (shell)
# /workspace/apps/inquest      <- backend, this repo
# /workspace/apps/inquest-ui   <- UI, sibling repo
ls ../inquest-ui
```

The backend continues to enforce its repo hygiene rule: coding lives in `src/`, `tests/`, `components/`; the UI bundle is a build artifact served from disk, never source.

**Alternative considered:** Monorepo `web/` directory inside the backend repo. Rejected — it mixes Node and Python gates, pollutes `ruff`/`mypy`/`pytest` runs, and forces UI releases to ride backend migrations.

---

### D2: Web-first TypeScript stack pinned now

**Decision:** React 18 plus Vite 5 plus TypeScript strict plus Tailwind CSS. Server state with TanStack Query, grids with TanStack Table, long lists with TanStack Virtual, code display with Shiki. No component framework beyond this set in this phase.

```json
// inquest-ui/package.json (excerpt)
{
  "name": "inquest-ui",
  "private": true,
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview",
    "test": "vitest run",
    "gen": "openapi-typescript http://127.0.0.1:8000/openapi.json -o src/api/schema.d.ts"
  },
  "dependencies": {
    "@tanstack/react-query": "^5.0.0",
    "@tanstack/react-table": "^8.0.0",
    "@tanstack/react-virtual": "^3.0.0",
    "react": "^18.3.0",
    "react-dom": "^18.3.0",
    "react-router-dom": "^6.0.0",
    "shiki": "^1.0.0"
  },
  "devDependencies": {
    "autoprefixer": "^10.0.0",
    "openapi-typescript": "^7.0.0",
    "tailwindcss": "^3.0.0",
    "typescript": "^5.0.0",
    "vite": "^5.0.0",
    "vitest": "^2.0.0"
  }
}
```

```ts
// inquest-ui/tsconfig.json (excerpt)
{
  "compilerOptions": {
    "target": "ES2022",
    "module": "ESNext",
    "strict": true,
    "noUncheckedIndexedAccess": true,
    "exactOptionalPropertyTypes": true,
    "skipLibCheck": true
  }
}
```

**Alternative considered:** Next.js with server components. Rejected — it introduces a second server topology before the BFF contract is proven and complicates same-process static serving.

---

### D3: BFF for auth, UI never touches provider tokens

**Decision:** Browser traffic authenticates to a small backend-for-frontend (BFF) with an `HttpOnly`, `Secure`, `SameSite=Lax` session cookie. The BFF completes local credential checks or the Entra OIDC code exchange and then calls the edge API with the resolved `tenant_id`. The SPA never reads an access token, never stores a secret in `localStorage`, and never builds an `Authorization` header.

```ts
// inquest-ui/src/api/session.ts
export type SessionScope = "operator" | "tenant";

export type SessionContext = {
  userId: string;
  tenantId: string | null; // null at operator scope (control plane, no tenant)
  scope: SessionScope;
  isAdmin: boolean;
  displayName: string;
};

export type SigninResult =
  | { kind: "session"; session: SessionContext }
  | {
      kind: "select_tenant";
      tenants: Array<{ tenantId: string; displayName: string; role: string; isDefault: boolean }>;
    };

export async function fetchSession(): Promise<SessionContext> {
  const res = await fetch("/bff/session", { credentials: "include" });
  if (!res.ok) throw new Error(`session failed: ${res.status}`);
  return (await res.json()) as SessionContext;
}

export async function signin(userId: string, password: string): Promise<SigninResult> {
  const res = await fetch("/bff/signin", {
    method: "POST",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ userId, password }),
  });
  if (!res.ok) throw new Error(`signin failed: ${res.status}`);
  const body = await res.json();
  if (body.select_tenant) return { kind: "select_tenant", tenants: body.tenants };
  return { kind: "session", session: body as SessionContext };
}

export async function switchTenant(tenantId: string): Promise<SessionContext> {
  const res = await fetch("/bff/session/tenant", {
    method: "POST",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ tenantId }),
  });
  if (!res.ok) throw new Error(`switch tenant failed: ${res.status}`);
  return (await res.json()) as SessionContext;
}

// Single 401 path: any authenticated call that loses its session
// redirects to signin, preserving intent for the post-login return.
export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(input, { ...init, credentials: "include" });
  if (res.status === 401) {
    const next = encodeURIComponent(window.location.pathname);
    window.location.assign(`/signin?next=${next}`);
    throw new Error("session expired");
  }
  return res;
}
```

The BFF in this phase is a thin same-origin route set mounted alongside the static bundle. It mints the session cookie, resolves the default tenant when the caller omits one, and rejects tenant-mismatched calls closed with the backend `AccessReason` vocabulary. Signin returns either a session cookie (zero or one live membership — the single-tenant case signs straight in) or a tenant-selection payload under a short-lived pre-auth ticket (several memberships); the unified `POST /bff/session/tenant` accepts a valid session (switching), a valid ticket (first login), or an operator-scoped root session scoping down into one of its tenants. `GET /bff/status → {operator_exists, sso_enabled, local_enabled, operators: [{id, displayName}]}` drives the landing page: signup vs signin, SSO button visibility (true when *any* operator has SSO configured), and IdP routing from the operator directory (`GET /bff/signin/sso` takes `operator_id`). Root bootstrap is tenantless: signup creates the operator plus its root credential and lands on an operator-scoped session, from which the console creates the first tenant and users. The SSO callback redirects back into the SPA with the outcome (session cookie set, selection required, or `?error=` code); the UI never sees provider tokens. The UI never probes per-id door availability (no such endpoint by design — that would be an enumeration oracle); both signin buttons show whenever the global flags allow.

**Alternative considered:** SPA-direct OIDC with PKCE and token in memory. Rejected — it pushes token lifecycle, rotation, and tenant scoping into script code and conflicts with the backend session rule of exactly one tenant per session.

---

### D4: Contract-first client generated from `/openapi.json`

**Decision:** The TypeScript client is generated from the live backend spec. `npm run gen` fetches the spec from a running dev server and writes `src/api/schema.d.ts`. Hand-written wrappers add `tenant_id` injection and closed-vocab narrowing; they never redefine shapes the spec already defines.

```ts
// inquest-ui/src/api/client.ts
import type { paths } from "./schema";

type RetrieveBody =
  paths["/v1/evidence/retrieve"]["post"]["requestBody"]["content"]["application/json"];
type RetrieveResult =
  paths["/v1/evidence/retrieve"]["post"]["responses"]["200"]["content"]["application/json"];

export async function postEvidenceRetrieve(
  tenantId: string,
  body: Omit<RetrieveBody, "tenant_id">,
): Promise<RetrieveResult> {
  const res = await fetch("/v1/evidence/retrieve", {
    method: "POST",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ ...body, tenant_id: tenantId }),
  });
  if (!res.ok) throw new Error(`evidence retrieve failed: ${res.status}`);
  return (await res.json()) as RetrieveResult;
}
```

Generation runs on every backend contract change. The UI build fails when the generated file is stale: CI runs the dev server, regenerates, and diffs.

**Alternative considered:** Hand-maintained fetch types per screen. Rejected — it drifts from the frozen Pydantic bodies within one change and reintroduces the exact mismatch class codegen eliminates.

---

### D5: Same-process static serving first

**Decision:** The backend serves the built SPA from disk under `/` while API routes stay under `/v1/` and BFF routes under `/bff/`. No CORS, no separate origin, no CDN in this phase. The SPA uses `BrowserRouter` with a backend fallback to `index.html` for unknown non-API paths.

```python
# src/inquest/edge/static_mount.py (structural skeleton, backend implements)
from pathlib import Path
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def mount_spa(app: FastAPI, dist_dir: Path) -> None:
    """Serve the sibling-repo build. API and BFF paths are never shadowed."""
    app.mount("/assets", StaticFiles(directory=dist_dir / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa_fallback(path: str) -> FileResponse:
        if path.startswith(("v1/", "bff/", "openapi.json", "docs", "redoc")):
            raise LookupError(f"no static fallback for api path: {path}")
        return FileResponse(dist_dir / "index.html")
```

```ts
// inquest-ui/vite.config.ts
import { defineConfig } from "vite";

export default defineConfig({
  build: { outDir: "dist", sourcemap: true },
  server: {
    proxy: {
      "/v1": "http://127.0.0.1:8000",
      "/bff": "http://127.0.0.1:8000",
    },
  },
});
```

**Alternative considered:** Separate Vercel/Netlify deploy from day one. Rejected — it forces cross-origin auth, doubles the deploy pipeline, and solves a scaling problem the project does not yet have.

---

### D6: Tenant-session routing discipline in the router

**Decision:** The router nests every authenticated route under `/t/:tenantId`. The `SessionContext` tenant and the URL tenant must match or the screen renders a closed-vocab denial and offers the default tenant. Switching tenants navigates to the new prefix, which drops all per-tenant Query caches for the previous tenant.

```tsx
// inquest-ui/src/routes.tsx
import { createBrowserRouter, redirect } from "react-router-dom";
import { AppShell } from "./shell/AppShell";
import { TenantPicker } from "./tenants/TenantPicker";
import { EvidencePage } from "./evidence/EvidencePage";
import { CodeSearchPage } from "./code/CodeSearchPage";
import { RunDetailPage } from "./runs/RunDetailPage";

export const router = createBrowserRouter([
  { path: "/", loader: () => redirect("/tenants") },
  { path: "/tenants", element: <TenantPicker /> },
  {
    path: "/t/:tenantId",
    element: <AppShell />,
    children: [
      { path: "evidence", element: <EvidencePage /> },
      { path: "code", element: <CodeSearchPage /> },
      { path: "runs/:investigationId", element: <RunDetailPage /> },
    ],
  },
]);
```

```ts
// inquest-ui/src/shell/tenantGuard.ts
import type { SessionContext } from "../api/session";

export function tenantMismatch(session: SessionContext, urlTenant: string): boolean {
  return session.tenantId !== urlTenant;
}
```

**Alternative considered:** Global tenant selector in a header with in-place state swap. Rejected — it violates the backend rule that switching tenants is a new session context and risks showing one tenant's rows under another tenant's label during the swap.

---

### D7: Four surfaces first, in this order

**Decision:** Build tenant picker, evidence retrieve, code search, then run detail. Each surface maps to one backend capability that exists today, except run detail which renders banked `TurnResult` and claim shapes in read-only form until orchestration routes land.

Evidence retrieve shows ranked rows grouped by `source` in gateway consult order with misses rendered as explicit absence cards carrying their `reason`. Code search shows hits with Shiki highlighting and stable `path` keys. Run detail shows investigation id, frame id, scope hints, routing strategy, and claim lists without inventing verdict controls.

**Alternative considered:** Starting with onboarding screens. Deferred, not rejected — operator, tenant, and user creation now exist on edge (nested under `/v1/operator/{operator_id}`, grants authorized per D3), so the tenant picker can grow an operator bootstrap flow once the four read surfaces land.

---

### D8: Misses are absence cards, never error banners

**Decision:** `EvidenceResult.misses` renders as neutral cards with the source name and the verbatim `reason`. An empty `entries` array with misses is a valid answer and keeps HTTP 200 styling. Only transport failures and non-2xx responses render as errors with retry.

```tsx
// inquest-ui/src/evidence/MissCard.tsx
export function MissCard({ source, reason }: { source: string; reason: string }) {
  return (
    <section aria-label={`${source} absence`}>
      <h3>{source}</h3>
      <p>No rows. Reason: {reason}</p>
    </section>
  );
}
```

**Alternative considered:** Collapsing misses into a tooltip on the result count. Rejected — it hides the closed-vocab reason the operator needs to decide whether to grant, configure, or narrow the pull.

## Data Storage

The UI owns no server persistence in this phase. Its only stored state is browser-local UI preference plus the BFF session cookie, which the UI never reads directly.

```ts
// inquest-ui/src/storage/uiPrefs.ts
export type UiPrefs = {
  lastTenantId: string | null;
  evidenceSources: Array<"code" | "table" | "catalog" | "log" | "row"> | null;
  codeLimit: number;
};

const KEY = "inquest.uiPrefs.v1";

export function loadPrefs(): UiPrefs {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return { lastTenantId: null, evidenceSources: null, codeLimit: 20 };
    return JSON.parse(raw) as UiPrefs;
  } catch {
    return { lastTenantId: null, evidenceSources: null, codeLimit: 20 };
  }
}

export function savePrefs(prefs: UiPrefs): void {
  sessionStorage.setItem(KEY, JSON.stringify(prefs));
}
```

Session identity lives in the `HttpOnly` BFF cookie and in the in-memory `SessionContext` returned by `/bff/session`. Membership lists, when the BFF exposes them, are cached per session in TanStack Query and never persisted to `localStorage`.

No IndexedDB, no cross-tenant caches, no secret material in any browser store. The Query cache key always includes the tenant id as its first segment, and tenant switching clears the previous tenant's entries.

## Data Structures

Backend shapes are generated into `src/api/schema.d.ts` and never redeclared. The UI defines only view-model narrowings and the few orchestration anticipations that have no edge route yet. Input and output stay separate.

```ts
// inquest-ui/src/evidence/viewModel.ts
export type EvidenceSourceView = "code" | "table" | "catalog" | "log" | "row";

export type EvidenceRowView = {
  tenantId: string;
  source: EvidenceSourceView;
  datasourceId: string;
  ref: string;
  snippet: string;
  score: number | null;
};

export type MissView = {
  source: EvidenceSourceView;
  datasourceId: string;
  reason: string;
};

export type EvidencePageView = {
  entries: EvidenceRowView[];
  total: number;
  truncated: boolean;
  limitationCode: string;
  misses: MissView[];
};
```

```ts
// inquest-ui/src/code/viewModel.ts
export type CodeSearchInput = {
  query: string;
  limit: number;
  repoRef: string;
  revision: string;
};

export type CodeHitView = {
  path: string;
  score: number | null;
  excerpt: string;
};
```

```ts
// inquest-ui/src/runs/viewModel.ts
// Read-only anticipation only. No edge route serves this yet; the BFF
// returns recorded turn shapes when available and an explicit empty state otherwise.
export type RunDetailView = {
  investigationId: string;
  frameId: string;
  routingStrategy: string;
  scopeHintRepos: string[];
  claims: Array<{
    text: string;
    status: "cited" | "partial" | "uncited";
    refs: string[];
  }>;
};
```

```ts
// inquest-ui/src/tenants/viewModel.ts
export type TenantOption = {
  tenantId: string;
  displayName: string;
  isDefault: boolean;
  isAdmin: boolean;
};
```

All `tenant_id` fields are treated as opaque immutable strings. The UI never splits, prefixes, or normalizes them; at creation time it posts `entered` to the operator-nested route (`POST /v1/operator/{operator_id}/tenants`) and confirms the composed full `{operator-prefix}-{entered}` string returned by the server with the user. User creation is likewise nested (`POST /v1/operator/{operator_id}/users`) and always carries the first membership, so no bare suspended user can exist. The single bootstrap call is `GET /v1/operator/{operator_id}`, which returns the operator with its tenants and every user with their role-tenant pairs.

## Interfaces

### REST API — consumed from the backend

| Method | Path | Request | Response | Description |
| ------ | ---- | ------- | -------- | ----------- |
| `GET` | `/healthz` | — | `{ok: boolean}` | Liveness probe backing the status pill |
| `POST` | `/v1/code/search` | `CodeSearchBody` | `CodeSearchResult` | Search the server checkout |
| `POST` | `/v1/logs/search` | `LogSearchRequest` | `LogSearchResult` | Search tenant logs |
| `POST` | `/v1/catalog/capture` | `CatalogCaptureBody` | `DatabaseCatalogResult` | Capture or refresh one catalog |
| `POST` | `/v1/evidence/retrieve` | `EvidenceRequest` | `EvidenceResult` | Pull ranked rows plus misses |
| `POST` | `/v1/operator` | `EnsureOperatorBody` | `Operator` | Ensure operator, capture tenant prefix |
| `GET` | `/v1/operator/{operator_id}` | — | `OperatorDetail` | Bootstrap: operator plus tenants plus users with role-tenant pairs |
| `POST` | `/v1/operator/{operator_id}/tenants` | `CreateTenantBody` | `Tenant` | Create tenant, id composed server-side |
| `GET` | `/v1/operator/tenants/{tenant_id}` | — | `Tenant` | Get tenant by natural key |
| `POST` | `/v1/operator/{operator_id}/users` | `CreateUserBody` | `OperatorUserDetail` | Create user with first membership |
| `GET` | `/v1/operator/users/{user_id}` | — | `OperatorUser` | Get user by natural key |
| `POST` | `/v1/operator/memberships` | `GrantMembershipBody` | `Membership` | Grant; granter must be tenant admin or operator root |
| `POST` | `/v1/operator/memberships/revoke` | `RevokeMembershipBody` | `{revoked: bool}` | Revoke; revoker must be tenant admin or root |
| `GET` | `/v1/operator/memberships` | `?user_id=` or `?tenant_id=` | `Membership[]` | List by user or tenant |
| `POST` | `/v1/operator/session/resolve` | `ResolveSessionBody` | `SessionContext` | Resolve session, default tenant when omitted |

Error responses follow the backend exception handlers: typed 4xx for validation and grant refusals with a machine-readable reason, never a bare 500 for an expected absence. Operator denials arrive as `403` with the `AccessReason` vocabulary (`no-session`, `not-a-member`, `suspended`, `tenant-mismatch`); missing rows as `404`; unconfigured operator wiring as `503`. Transport failures render with retry; `ungranted:<reason>` renders as a grant-guidance card naming the missing capability.

### BFF routes — owned with the backend team

| Method | Path | Request | Response | Description |
| ------ | ---- | ------- | -------- | ----------- |
| `GET` | `/bff/status` | — | `{operator_exists, sso_enabled, local_enabled}` | Landing discovery: signup vs signin, SSO button |
| `POST` | `/bff/signup` | operator + root password | `SessionPayload` (operator scope) | Empty-state only; tenantless bootstrap, lands on the operator console |
| `POST` | `/bff/signin` | `{userId, password}` | session cookie, or `{select_tenant, tenants[]}` | Local door; 0/1/N membership branch |
| `GET` | `/bff/signin/sso?operator_id=…&mode=…` | operator id + mode | 302 to provider | Start OIDC code flow against that operator's IdP; 400 when SSO is not configured |
| `GET` | `/bff/callback` | provider redirect | 302 into SPA | Code exchange; operator binding yields operator scope (`/operator`), users get tenant session or chooser, unknown subjects yield signup ticket |
| `GET` | `/bff/signin/sso?mode=link` | — (authed) | 302 to provider | Start SSO link; callback binds attestation to session user |
| `GET` | `/bff/session` | — | `SessionPayload` | Current session: user, nullable tenant, scope, admin flag |
| `POST` | `/bff/session/tenant` | `{tenantId}` | `SessionPayload` | Switch (session), first login (pre-auth ticket), or operator down-scoping |
| `GET` | `/bff/session/choices` | — (pre-auth ticket) | `{tenants[]}` | Choice list for the SSO chooser page |
| `POST` | `/bff/signout` | — | `{ok: true}` | Clear session and ticket cookies |

Auth failure kinds the UI maps to messages: `invalid_credentials` (unknown user, wrong password, or missing credential — identical by design), `locked`, `local_disabled`, `not-a-member`, `suspended`, `no-session`, `tenant-mismatch`, plus `429` throttle. Signup conflicts surface field-named `400`s per the validation table in the operator-management design (D15).

### GUI components

| Component | Properties | Events |
| --------- | ---------- | ------ |
| `TenantPicker` | `options: TenantOption[]` | `onSelect(tenantId)` |
| `EvidencePage` | `tenantId: string` | `onRetry()`, `onNarrowSources(sources)` |
| `EvidenceGrid` | `view: EvidencePageView` | `onCite(ref)` |
| `MissCard` | `source, reason` | — |
| `CodeSearchPage` | `tenantId: string` | `onSearch(input)`, `onRetry()` |
| `CodeHitList` | `hits: CodeHitView[]` | `onOpen(path)` |
| `RunDetailPage` | `tenantId, investigationId` | `onRetry()` |
| `StatusPill` | `health: boolean` | — |

### CLI commands

| Command | Arguments | Description |
| ------- | --------- | ----------- |
| `npm run dev` | — | Vite dev server with `/v1` and `/bff` proxied to the edge dev server |
| `npm run gen` | — | Regenerate `src/api/schema.d.ts` from the running backend spec |
| `npm run build` | — | Type-check then production bundle into `dist/` |
| `npm run test` | — | Vitest unit suite for view models and guards |

## Accessibility

### Visual Design

- **Color contrast:** All text meets WCAG 2.1 AA minimum contrast ratios (4.5:1 for normal text, 3:1 for large text and UI components). Verify with automated checks during development.
- **Color as the only indicator:** Source badges, confidence chips, and miss cards pair color with text labels and icons. No status is conveyed by color alone.
- **Focus indicators:** All interactive elements show visible focus. Do not remove outlines without providing an equivalent indicator.
- **Motion and animation:** Respect `prefers-reduced-motion`. Loading skeletons render as static blocks when the OS preference requests reduced motion.

### Screen Reader Support

- **Semantic HTML:** Use native `button`, `nav`, `main`, `table`, and heading elements for evidence grids and hit lists. Apply ARIA roles only where native semantics fall short.
- **Labels and descriptions:** Every search input, source filter, and tenant option has a visible label programmatically associated with its control.
- **Live regions:** Evidence and code results announce through `aria-live="polite"` summaries giving row counts and miss counts. Transport errors use `role="alert"`.
- **Status messages:** Validation messages name the field, state the problem in plain language, and suggest a correction.

### Keyboard Navigation

- **Complete keyboard access:** Tenant picking, source filtering, searching, retrying, and opening a hit are all operable by keyboard with no traps.
- **Logical tab order:** Tab order follows the visual order: tenant context, then query inputs, then results. No positive `tabindex` values.
- **Custom shortcuts:** The `/` key focuses the query box on evidence and code pages. The shortcut is documented in the input label and does not override screen-reader keys.

### Forms and Input

- **Field association:** Labels pair with inputs via `for` and `id`. Source checkboxes group under `fieldset` with `legend`.
- **Error identification:** Field errors use `aria-invalid` and `aria-describedby` pointing at the message text.
- **Autofill support:** Signin and signup fields carry correct `autocomplete` values (`username`, `current-password`, `new-password`). The tenant-choose step is a list of buttons, one per tenant, each labelled with display name plus role; the default tenant is marked Recommended.

## Implementation Detail

Build order in the sibling repo: scaffold, generated client, session shell, tenant picker, evidence page, code page, run-detail anticipation, static-serving verification.

```ts
// inquest-ui/src/main.tsx
import { StrictMode } from "react";
import { RouterProvider } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { router } from "./routes";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 30_000 },
  },
});

export function App() {
  return (
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>
  );
}
```

```tsx
// inquest-ui/src/shell/AppShell.tsx
import { NavLink, Outlet, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { fetchSession } from "../api/session";

export function AppShell() {
  const { tenantId = "" } = useParams();
  const session = useQuery({ queryKey: ["session"], queryFn: fetchSession });

  if (session.isPending) return <p aria-live="polite">Loading session.</p>;
  if (session.isError) return <p role="alert">Session failed to load.</p>;
  if (session.data.tenantId !== tenantId) {
    return (
      <p role="alert">
        This session covers {session.data.tenantId}, not {tenantId}. Pick the matching tenant.
      </p>
    );
  }
  return (
    <div>
      <nav aria-label="Tenant">
        <NavLink to={`/t/${tenantId}/evidence`}>Evidence</NavLink>
        <NavLink to={`/t/${tenantId}/code`}>Code</NavLink>
      </nav>
      <main>
        <Outlet />
      </main>
    </div>
  );
}
```

```tsx
// inquest-ui/src/evidence/EvidencePage.tsx
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { postEvidenceRetrieve } from "../api/client";
import { MissCard } from "./MissCard";

export function EvidencePage({ tenantId }: { tenantId: string }) {
  const [query, setQuery] = useState("");
  const result = useQuery({
    queryKey: ["evidence", tenantId, query],
    queryFn: () => postEvidenceRetrieve(tenantId, { query, limit: 50 }),
    enabled: query.length > 0,
  });

  return (
    <section aria-label="Evidence">
      <label htmlFor="evidence-query">Question or identifier</label>
      <input
        id="evidence-query"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="e.g. failed transfer lookup"
      />
      {result.isPending && query && <p aria-live="polite">Pulling evidence.</p>}
      {result.isError && <p role="alert">Evidence pull failed. Retry.</p>}
      {result.data && (
        <>
          <p aria-live="polite">
            {result.data.entries.length} rows, {result.data.misses.length} misses.
            {result.data.truncated ? " Results truncated." : ""}
          </p>
          <ul>
            {result.data.entries.map((row) => (
              <li key={`${row.source}:${row.ref}`}>
                [{row.source}] {row.ref} — {row.snippet}
              </li>
            ))}
          </ul>
          {result.data.misses.map((miss) => (
            <MissCard
              key={miss.source}
              source={miss.source}
              reason={miss.reason || "empty"}
            />
          ))}
        </>
      )}
    </section>
  );
}
```

```tsx
// inquest-ui/src/code/CodeSearchPage.tsx
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

async function postCodeSearch(tenantId: string, query: string) {
  const res = await fetch("/v1/code/search", {
    method: "POST",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ tenant_id: tenantId, query, limit: 20 }),
  });
  if (!res.ok) throw new Error(`code search failed: ${res.status}`);
  return res.json();
}

export function CodeSearchPage({ tenantId }: { tenantId: string }) {
  const [query, setQuery] = useState("");
  const result = useQuery({
    queryKey: ["code", tenantId, query],
    queryFn: () => postCodeSearch(tenantId, query),
    enabled: query.length > 0,
  });

  return (
    <section aria-label="Code search">
      <label htmlFor="code-query">Identifier or question</label>
      <input
        id="code-query"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {result.data && (
        <ul>
          {(result.data.hits ?? []).map((hit: { path: string; snippet: string }) => (
            <li key={hit.path}>
              {hit.path} — {hit.snippet.slice(0, 200)}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
```

Settings are Vite environment values only, never secrets. The only required value in this phase is the dev proxy target, which defaults to the local edge server.

```ts
// inquest-ui/src/config.ts
export const config = {
  apiBase: import.meta.env.VITE_API_BASE ?? "",
} as const;
```

## Migrations

No database migrations. The sibling repo starts empty and scaffolds in this order: Vite app, TypeScript strict config, Tailwind, router plus Query providers, generated schema, session shell, tenant picker, evidence page, code page, run-detail anticipation. The backend adds the static mount in one change with no schema impact and no dual readers: unknown non-API paths fall back to `index.html`, API and BFF paths never fall back.

## Testing Philosophy

### View-model mapping

Verify each backend envelope maps to its view without dropping the closed vocabularies: rows keep `source` and `ref` verbatim, misses keep `reason` verbatim, empty entries with misses render as valid absence rather than an error state.

### Tenant guard

Verify the shell renders the mismatch denial when the URL tenant differs from the session tenant, and that switching tenants issues the BFF call and clears the previous tenant's Query entries before rendering the new context.

### Contract freshness

Run the dev edge server, regenerate the schema, and fail when the checked-in generated file differs. This pins the UI to the frozen Pydantic bodies without manual review of every field.

### Error paths

Verify transport failures render retry affordances with `role="alert"`, grant refusals render guidance naming the missing capability, and validation failures name the field with a correction. Never assert an empty evidence answer as an error. Verify the auth matrix: bad credentials and unknown users share one message, lockout and local-disabled render distinctly, the multi-tenant signin lands on the chooser with roles marked, and any `401` mid-investigation redirects to `/signin?next=` preserving intent.

### Accessibility checks

Verify keyboard-only flows through picker, search, and retry; verify live-region announcements for result counts; verify contrast and focus visibility in the built bundle before handover acceptance.

## Documentation Plan

### `README.md` in the sibling repo

**Audience:** UI developers

Document the scaffold, the `npm run gen` contract step against a running backend, the dev proxy, the BFF session model, tenant-prefixed routing, and the static-serving verification against the backend fallback.

### `docs/api-contract.md` in the sibling repo

**Audience:** UI developers

Document the five consumed edge routes with request and response shapes copied from the generated schema at the time of writing, the closed vocabularies rendered verbatim, and the rule that the generated file wins over this prose on any conflict.

### `docs/auth.md` in the sibling repo

**Audience:** UI developers and reviewers

Document the BFF session and pre-auth ticket cookie attributes, the local plus Entra flows (including signup, first-login tenant choice, SSO link, and the callback redirect targets plus `?error=` codes) at a level that names the exchange without embedding provider secrets, tenant switching as a new session context, the single `401` path, and the rule that the SPA never stores tokens.

### `docs/accessibility.md` in the sibling repo

**Audience:** UI developers and reviewers

Document the AA contrast checks, keyboard map, live-region behavior, focus handling, and the reduced-motion fallback, with the verification steps run before each milestone.

## Risks / Trade-offs

### Backend routes the UI anticipates do not exist yet

**Risk:** Intake submission, orchestration runs, and tenant onboarding writes have no edge routes today. A UI built against imagined endpoints will not run against the current backend.

**Mitigation:** The four surfaces consume only the five routes that exist. Run detail renders recorded shapes as read-only anticipation with an explicit empty state, and intake types stay stubbed until the backend team exposes them.

### Generated client drifts from the backend

**Risk:** The backend evolves its frozen bodies and the checked-in generated types silently go stale, producing runtime 422s the TypeScript build cannot see.

**Mitigation:** CI regenerates from a live dev server and diffs. A dirty diff fails the build, so drift is caught at generation time rather than in the browser.

### Tenant context leaks between sessions

**Risk:** Query caches keyed without the tenant id show one tenant's rows under another tenant's URL after a switch.

**Mitigation:** Every Query key starts with the tenant id, switching clears the prior tenant's entries, and the shell mismatch guard blocks rendering until session and URL agree.

### Static serving couples UI releases to backend deploys

**Risk:** Same-process serving means the bundle ships when the backend ships, which slows UI iteration once both sides move fast.

**Mitigation:** Accept the coupling for this phase to avoid cross-origin auth and dual pipelines. Split to a dedicated static host only when UI release cadence demands it, keeping the BFF origin rules unchanged.

### Shiki bundle weight

**Risk:** Full Shiki grammars bloat the bundle and slow first paint on the code page.

**Mitigation:** Load only the grammars the product needs first (Python, Java, SQL, properties), lazy-load the highlighter on the code route, and keep server-rendered excerpts as plain text until highlighting resolves.
