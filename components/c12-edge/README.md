# C12 — Edge

Kind-D edge and surfaces. First slice only: gateway routes served over HTTP
so integration tests verify the real runtime — real serialization, real
backends, real error mapping. MCP, CLI, and chat surfaces are deferred.

## Boundary contract

- **Owns:** the HTTP surface for gateway ports (`/healthz`, `/v1/code/search`,
  `/v1/logs/search`, `/v1/catalog/capture`, `/v1/evidence/retrieve`), DTO
  validation at the boundary, the typed error map (validation → 400, grant
  refusal → 403, provider faults → 502/504 with kind, unexpected → 500 with
  `exc_type` only).
- **Does-not-own:** evidence semantics (C04), code intelligence (C05),
  runtime adapters (C06), profiles and grants (C11), persistence of any kind.
- **Ships-as:** a FastAPI app built by `create_app(services)` from
  already-built port implementations. No globals, no engine creation, no
  secret handling — services arrive fully wired; routes only validate,
  delegate, and translate errors.
- **Deployment boundary:** `EdgeConfig(deployment="scratch")` mounts the
  intentionally unauthenticated `POST /v1/agent/route` provider-wiring route.
  `EdgeConfig(deployment="production")` omits that router; production callers
  must pass the configuration explicitly. The default remains `scratch` so
  existing local and test `create_app` callers retain their behavior.
- **Interfaces:** this component consumes ports; it defines none yet, so the
  manifest's `ports` stays empty until a C12-owned surface needs one.

## Physical mapping

Production code lives under `src/inquest/edge/` (owned by this component
per the manifest's `core_package`). `app.py` holds the factory, `models.py`
the HTTP-only bodies, `errors.py` the typed mapping, `routes_gateway.py` the
routes. This directory holds the contract surface: `README.md`,
`manifest.py`, `interface.py`, `config.py`, and `tests/`.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests layout (landed)
gateway routes over C04/C05/C06 ports (landed)
typed error mapping with tests (landed)
integration suite under tests/integration (landed)
```

Each build step gates on template conformance, pure-core unit tests, and
clean ruff, mypy strict, and pytest with the coverage floor held.

## Data Storage

No domain tables. No boundary cache. Request bodies never carry corpus text
beyond per-call queries; DSNs arrive per request and are never logged.
