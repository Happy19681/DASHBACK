# Dashboard API

FastAPI service for the dashboard overview, transactions, product revenue, and CRUD-backed sidebar pages.

## Start

Copy `.env.example` to `.env`, replace the MongoDB and auth placeholders, then run from this folder:

```powershell
uv run fastapi dev dashboard_app.py
```

The frontend uses `http://localhost:8000/api` by default. Set `VITE_API_URL` in `Dashboard/.env` only when the API runs at a different URL. Interactive API docs are at `http://localhost:8000/docs`.

For deployment, set `VITE_API_URL` to the deployed API's `/api` URL and set `DASHBOARD_ORIGINS` to a comma-separated list of allowed frontend origins.

## Deploy the backend

The API includes a Dockerfile and a root-level `render.yaml` Blueprint for Render. The Blueprint uses Render's free web-service plan and sets port `10000` and `/health` as the health check. Render's free services can spin down while idle. See [Render's free instance details](https://render.com/docs/free).

To create the Render service, push this repository to a Git host, choose **New → Blueprint** in Render, and connect the repository. Render will ask for `MONGO_URI`; enter it in Render's environment prompt, not in this repository. Confirm MongoDB network access allows the deployed service to connect. The blueprint builds from the repository-root `Dockerfile`.

The service environment is configured with these values; do not put production secrets in source files:

- `MONGO_URI`: the MongoDB connection string, with network access enabled for the host.
- `JWT_SECRET`: a private, random signing key with at least 32 characters.
- `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD`: private values used once to create the first admin. The password must have at least 12 characters.
- `DASHBOARD_ORIGINS`: the allowed local and deployed frontend origins, comma-separated.
- `MONGO_DATABASE` and `MONGO_COLLECTION` are optional; they default to `Dashboard-DB` and `Transactions`.

Copy `.env.example` to `.env` for local setup and replace its placeholders. Generate a signing key with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Set the three auth variables as private Render environment values before deploying. The API refuses to start without a valid JWT secret and an active administrator. The initial admin is created once; changing the environment password later will not overwrite an existing account.

## Authentication and authorization

- `POST /api/auth/login` accepts an email and password and returns a 30-minute HS256 JWT.
- Send protected API requests with `Authorization: Bearer <accessToken>`.
- `GET /api/auth/me` returns the signed-in administrator account.
- Transactions, dashboard metrics, revenue breakdowns, and all dashboard page resource routes require an active administrator token. Health checks and login remain public.
- Passwords are stored as PBKDF2-SHA256 hashes. Public registration is disabled; the initial admin is provisioned through environment values.

After deploy, open `/health` on the service URL. It should return `database: connected`. To connect the local frontend, copy `Dashboard/.env.example` to `Dashboard/.env.local` and replace the example with the actual Render URL plus `/api`. Later, set the same `VITE_API_URL` in the frontend hosting settings and rebuild/redeploy the frontend. Vite reads it at build time.

The API stores dashboard records in the `Dashboard-DB.Transactions` collection by default. Override those names with `MONGO_DATABASE` and `MONGO_COLLECTION` if needed.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/transactions` | Search, filter, sort, and paginate transactions |
| `POST` | `/api/transactions` | Add a transaction |
| `GET` | `/api/transactions/{id}` | Read one transaction |
| `PATCH` | `/api/transactions/{id}` | Edit transaction fields |
| `DELETE` | `/api/transactions/{id}` | Delete one transaction |
| `DELETE` | `/api/transactions/bulk` | Delete `{ "ids": ["..."] }` |
| `GET` | `/api/dashboard/metrics?period=Daily&date=2026-11-18` | Period metrics and chart buckets |
| `GET` | `/api/dashboard/revenue-breakdown?start=2026-11-01&end=2026-11-18` | Revenue grouped by product for the chart date range |
| `GET` | `/api/resources/{resource}` | Search and list records for a dashboard page |
| `POST` | `/api/resources/{resource}` | Create a page record |
| `GET` | `/api/resources/{resource}/{id}` | Read one page record |
| `PATCH` | `/api/resources/{resource}/{id}` | Update a page record |
| `DELETE` | `/api/resources/{resource}/{id}` | Delete a page record |
| `POST` | `/api/auth/login` | Sign in and receive an access token |
| `GET` | `/api/auth/me` | Read the signed-in administrator account |
| `GET` | `/health` | Service health |

Page resource names are `products`, `reports`, `messages`, `team-performance`, `campaigns`, `customers`, `channels`, `orders`, `roles`, `billing`, `integrations`, `support`, `help-center`, and `settings`. These records are stored in `DashboardPageRecords` by default; `PAGE_RECORDS_COLLECTION` can override the collection name.

Transaction create fields are `customer`, `product`, `status`, `quantity`, `unitPrice`, and optional ISO `date`. Status is `Success`, `Pending`, or `Refunded`. Revenue and product breakdowns count successful transactions. The conversion card reports successful transactions divided by all transactions because this dashboard does not yet collect website visits. Metrics compare with the immediately preceding period of the same length; the sales chart compares monthly revenue with the prior year.
